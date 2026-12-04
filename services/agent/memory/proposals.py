"""Pending memory proposals.

This module inserts pending rows only. Active memories are created by
services.agent.memory.decisions after an explicit approve.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import uuid4

from services.agent.memory.evaluation import (
    confirmation,
    interaction_language,
    location_question,
)
from services.agent.memory.locations import AmbiguousLocation, UnknownLocation, resolve_location
from services.agent.memory.models import MemoryUnavailable, ProhibitedMemory
from services.agent.memory.postgres import PostgresMemoryRepository
from services.agent.memory.validation import (
    require_category,
    require_display,
    require_fact,
    require_session,
    require_trace,
    subject_key,
)

PENDING_DAYS = 7
_ACTOR_TYPE = "unauthenticated_session"
_ONE_OFF = re.compile(
    r"\b(average ticket|ticket promedio)\b|"
    r"\b(thanks|thank you|gracias|de nada)\b|"
    r"\b(translate|translation|traduce|traducci[oó]n|how do you say|c[oó]mo se dice)\b|"
    r"\b(just for today|only for today|this shift only|solo por hoy|solo hoy)\b|"
    r"\b(i think|maybe|might|possibly|creo que|tal vez|quiz[aá])\b|"
    r"\b(i heard|someone said|me dijeron|escuch[eé] que|hearsay)\b",
    re.I,
)
_COMPLAINT = re.compile(r"\b(complaint|complained|queja)\b", re.I)
_RECURRING = re.compile(r"\b(recurring|again|every|siempre|otra vez)\b", re.I)
_PAYROLL = re.compile(
    r"\b(payroll|annual salary|salary|compensation|performance reviews?)\b",
    re.I,
)
_CONTACT = re.compile(
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\+\d{1,3}[\s.-]?\d|"
    r"\b(brasa points balance|customer email|customer phone)\b",
    re.I,
)


class PendingRepository(Protocol):
    def find_pending(self, session_id: str, now: datetime) -> dict[str, Any] | None: ...

    def discard_expired(self, session_id: str, now: datetime) -> None: ...

    def insert_pending(self, proposal: dict[str, Any], audit: dict[str, Any]) -> None: ...

    def insert_audit(self, audit: dict[str, Any]) -> None: ...


class MemoryReader(Protocol):
    def retrieve(
        self,
        location: str,
        *,
        category: str | None = None,
        subject: str | None = None,
    ) -> list[Any]: ...


@dataclass(frozen=True)
class Consideration:
    answer: str
    proposal: dict[str, Any] | None
    saved: bool


class ProposalStore:
    """Validate one model candidate and, when it is eligible, store it as pending."""

    def __init__(
        self,
        repository: PendingRepository | None = None,
        memories: MemoryReader | None = None,
    ) -> None:
        self._repository = repository if repository is not None else PostgresMemoryRepository()
        self._memories = memories

    def consider(
        self,
        *,
        session_id: str,
        origin_trace_id: str,
        question: str,
        candidate: dict[str, Any],
        answer: str,
    ) -> Consideration:
        require_session(session_id)
        require_trace(origin_trace_id)
        language = interaction_language(question)
        now = datetime.now(timezone.utc)
        self._repository.discard_expired(session_id, now)
        current = self._repository.find_pending(session_id, now)
        if current is not None:
            return Consideration(answer, _public(current), False)
        if _ineligible(question) or _ineligible(str(candidate.get("fact_text") or "")):
            return Consideration(answer, None, False)
        try:
            fact = require_fact(str(candidate.get("fact_text") or ""))
            if _sensitive(question):
                raise ProhibitedMemory("payroll" if _PAYROLL.search(question) else "customer_pii")
            category = require_category(str(candidate.get("category") or ""))
            display = require_display(str(candidate.get("subject") or ""))
            key = subject_key(display)
            location_key = resolve_location(str(candidate.get("location") or ""))
        except ProhibitedMemory as exc:
            self._audit_refusal(session_id, origin_trace_id, "refused_prohibited", exc.reason, now)
            return Consideration(answer, None, False)
        except (AmbiguousLocation, UnknownLocation) as exc:
            self._audit_refusal(session_id, origin_trace_id, "refused_location", exc.reason, now)
            return Consideration(_append(answer, location_question(language)), None, False)
        except Exception:
            return Consideration(answer, None, False)
        if _complaint(question) or _complaint(fact):
            return Consideration(answer, None, False)
        operation, target = self._compare(location_key, category, key, fact)
        if operation is None:
            return Consideration(answer, None, False)
        rationale = _rationale(candidate.get("rationale"))
        ref = _provenance(candidate.get("verification_ref"))
        proposal_id = str(uuid4())
        row = {
            "proposal_id": proposal_id,
            "session_id": session_id,
            "operation": operation,
            "location_key": location_key,
            "category": category,
            "subject_key": key,
            "subject_display": display,
            "proposed_text": fact,
            "language": language,
            "rationale": rationale,
            "target_memory_id": target,
            "verification_status": "unverified",
            "verification_ref": ref,
            "status": "pending",
            "supersedes_proposal_id": None,
            "origin_trace_id": origin_trace_id,
            "created_at": now,
            "updated_at": now,
            "pending_until": now + timedelta(days=PENDING_DAYS),
        }
        self._repository.insert_pending(row, _audit(row, "proposal_created", "pending", None))
        note = confirmation(language, location_key, fact)
        return Consideration(_append(answer, note), _public(row), True)

    def _compare(
        self, location_key: str, category: str, key: str, fact: str
    ) -> tuple[str | None, str | None]:
        if self._memories is None:
            return "create", None
        rows = [
            row
            for row in self._memories.retrieve(location_key, category=category)
            if getattr(row, "subject_key", None) == key and getattr(row, "status", "active") == "active"
        ]
        if len(rows) > 1:
            return None, None
        if not rows:
            return "create", None
        current = rows[0]
        if str(current.fact_text).strip() == fact:
            return None, None
        return "supersede", str(current.memory_id)

    def _audit_refusal(
        self,
        session_id: str,
        origin_trace_id: str,
        event_type: str,
        reason: str,
        now: datetime,
    ) -> None:
        del origin_trace_id
        self._repository.insert_audit(
            {
                "event_id": str(uuid4()),
                "occurred_at": now,
                "event_type": event_type,
                "proposal_id": None,
                "memory_id": None,
                "session_id": session_id,
                "actor_id": None,
                "actor_type": _ACTOR_TYPE,
                "outcome": "refused",
                "reason_code": reason,
            }
        )


def proposal_store() -> ProposalStore:
    return ProposalStore(PostgresMemoryRepository(), _ActiveMemoryReader())


class _ActiveMemoryReader:
    def retrieve(
        self,
        location: str,
        *,
        category: str | None = None,
        subject: str | None = None,
    ) -> list[Any]:
        from services.agent.memory.store import MemoryStore

        return MemoryStore(PostgresMemoryRepository()).retrieve(
            location, category=category, subject=subject
        )


def _ineligible(text: str) -> bool:
    return _ONE_OFF.search(text) is not None


def _complaint(text: str) -> bool:
    return _COMPLAINT.search(text) is not None and _RECURRING.search(text) is None


def _sensitive(text: str) -> bool:
    return _PAYROLL.search(text) is not None or _CONTACT.search(text) is not None


def _rationale(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return "The manager stated an operational fact."
    return value.strip()[:400]


def _provenance(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 120:
        return None
    return cleaned


def _append(answer: str, note: str) -> str:
    if note in answer:
        return answer
    return f"{answer.rstrip()}\n\n{note}"


def _audit(row: dict[str, Any], event_type: str, outcome: str, reason: str | None) -> dict[str, Any]:
    return {
        "event_id": str(uuid4()),
        "occurred_at": row["created_at"],
        "event_type": event_type,
        "proposal_id": row["proposal_id"],
        "memory_id": None,
        "session_id": row["session_id"],
        "actor_id": None,
        "actor_type": _ACTOR_TYPE,
        "outcome": outcome,
        "reason_code": reason,
    }


def _public(row: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "proposal_id": str(row["proposal_id"]),
        "operation": row["operation"],
        "location": row["location_key"],
        "category": row["category"],
        "subject": row["subject_display"],
        "proposed_content": row["proposed_text"],
        "verification_status": "unverified",
        "language": row["language"],
        "rationale": row["rationale"],
    }
    if row.get("target_memory_id"):
        payload["target_memory_id"] = str(row["target_memory_id"])
    return payload


