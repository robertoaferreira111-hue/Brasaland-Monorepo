"""Decide a pending proposal for its owning session.

The model action is untrusted. The server owns the session match, the pending
row, and every write. Approve is the only path that creates an active memory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import uuid4

from services.agent.memory.evaluation import (
    clarification,
    confirmation,
    interaction_language,
)
from services.agent.memory.locations import AmbiguousLocation, UnknownLocation, resolve_location
from services.agent.memory.models import (
    Batch,
    InvalidMemory,
    MemoryUnavailable,
    ProhibitedMemory,
)
from services.agent.memory.postgres import PostgresMemoryRepository
from services.agent.memory.validation import (
    REVIEWED_CATEGORIES,
    require_category,
    require_display,
    require_fact,
    require_session,
    require_trace,
    subject_key,
)

PENDING_DAYS = 7
_ACTOR_TYPE = "unauthenticated_session"
_BARE_YES = re.compile(r"^\s*(yes|s[ií])\s*[.!?]?\s*$", re.I)
_APPROVE = re.compile(
    r"\b("
    r"yes,?\s*remember|remember\s+(that|it|this)|please\s+remember|"
    r"s[ií],?\s*recu[eé]rdalo|recu[eé]rdalo|gu[aá]rdalo|"
    r"yes,?\s*save\s+(that|it|this)|save\s+that"
    r")\b",
    re.I,
)
_REJECT = re.compile(
    r"\b("
    r"no,?\s*(don'?t|do not)\s+(remember|save)|do not remember|"
    r"don'?t remember|reject|discard that|forget that|"
    r"no,?\s*(lo\s+)?(recuerdes|guardes)|no lo recuerdes|no lo guardes"
    r")\b",
    re.I,
)


class DecisionRepository(Protocol):
    def find_pending(self, session_id: str, now: datetime) -> dict[str, Any] | None: ...

    def find_proposal(self, session_id: str, proposal_id: str) -> dict[str, Any] | None: ...

    def find_memory_for_proposal(self, proposal_id: str) -> dict[str, Any] | None: ...

    def find_active(
        self, location_key: str, category: str, subject_key: str
    ) -> dict[str, Any] | None: ...

    def get(self, memory_id: str) -> dict[str, Any] | None: ...

    def discard_expired(self, session_id: str, now: datetime) -> None: ...

    def commit(self, batch: Batch) -> None: ...


@dataclass(frozen=True)
class DecisionResult:
    answer: str
    proposal: dict[str, Any] | None
    outcome: str


class DecisionStore:
    """Apply approve, reject, edit, ambiguous, or discard to one session's pending row."""

    def __init__(self, repository: DecisionRepository | None = None) -> None:
        self._repository = repository if repository is not None else PostgresMemoryRepository()

    def decide(
        self,
        *,
        session_id: str,
        origin_trace_id: str,
        question: str,
        answer: str,
        action: str,
        revision: dict[str, Any] | None = None,
        claimed_proposal_id: str | None = None,
    ) -> DecisionResult:
        require_session(session_id)
        require_trace(origin_trace_id)
        language = interaction_language(question)
        now = datetime.now(timezone.utc)
        self._repository.discard_expired(session_id, now)
        pending = self._repository.find_pending(session_id, now)
        if claimed_proposal_id and pending is None:
            foreign = self._repository.find_proposal(session_id, str(claimed_proposal_id))
            if foreign is None:
                return DecisionResult(answer, None, "ignored")
            if foreign["status"] != "pending":
                return DecisionResult(answer, None, "stale")
            return DecisionResult(answer, None, "expired")
        if pending is None:
            return DecisionResult(answer, None, "ignored")
        if claimed_proposal_id and str(claimed_proposal_id) != str(pending["proposal_id"]):
            return DecisionResult(answer, _public(pending), "ignored")
        action = action.strip().casefold()
        if action == "approve":
            return self._approve(pending, session_id, origin_trace_id, question, answer, language, now)
        if action == "reject":
            return self._reject(pending, session_id, origin_trace_id, question, answer, language, now)
        if action == "edit":
            return self._edit(
                pending, session_id, origin_trace_id, question, answer, language, now, revision
            )
        if action == "ambiguous":
            return self._ambiguous(pending, session_id, origin_trace_id, answer, language, now)
        if action == "discard":
            return self._discard(pending, session_id, origin_trace_id, answer, now)
        return DecisionResult(answer, _public(pending), "ignored")

    def _approve(
        self,
        pending: dict[str, Any],
        session_id: str,
        origin_trace_id: str,
        question: str,
        answer: str,
        language: str,
        now: datetime,
    ) -> DecisionResult:
        if _BARE_YES.fullmatch(question.strip()) or _APPROVE.search(question) is None:
            return self._ambiguous(pending, session_id, origin_trace_id, answer, language, now)
        existing = self._repository.find_memory_for_proposal(str(pending["proposal_id"]))
        if existing is not None and existing["status"] == "active":
            return DecisionResult(
                _append(answer, _approved_note(language, pending["location_key"])),
                None,
                "duplicate_noop",
            )
        try:
            require_fact(str(pending["proposed_text"]))
        except (InvalidMemory, ProhibitedMemory):
            return DecisionResult(answer, _public(pending), "refused")
        operation = pending["operation"]
        target = pending.get("target_memory_id")
        active = self._repository.find_active(
            pending["location_key"], pending["category"], pending["subject_key"]
        )
        if operation == "create":
            if active is not None:
                if str(active["fact_text"]).strip() == str(pending["proposed_text"]).strip():
                    batch = _status_batch(pending, session_id, "approved", origin_trace_id, now)
                    batch.audits.append(
                        _audit(pending, session_id, "duplicate_noop", "duplicate_noop", None, now)
                    )
                    self._repository.commit(batch)
                    return DecisionResult(
                        _append(answer, _approved_note(language, pending["location_key"])),
                        None,
                        "duplicate_noop",
                    )
                return DecisionResult(answer, _public(pending), "conflict")
            memory_id = str(uuid4())
            batch = _status_batch(pending, session_id, "approved", origin_trace_id, now)
            batch.memories.append(
                _memory_from_proposal(pending, memory_id, version=1, supersedes=None, now=now)
            )
            batch.consolidations.append(
                _consolidation(pending, "created", None, memory_id, now)
            )
            batch.audits.append(
                _audit(pending, session_id, "approved", "created", memory_id, now)
            )
            self._repository.commit(batch)
            return DecisionResult(
                _append(answer, _approved_note(language, pending["location_key"])),
                None,
                "approved",
            )
        if operation != "supersede" or not target:
            return DecisionResult(answer, _public(pending), "refused")
        current = self._repository.get(str(target))
        if current is None or current["status"] != "active":
            return DecisionResult(answer, _public(pending), "stale")
        if (
            current["location_key"] != pending["location_key"]
            or current["category"] != pending["category"]
            or current["subject_key"] != pending["subject_key"]
        ):
            return DecisionResult(answer, _public(pending), "conflict")
        if str(current["fact_text"]).strip() == str(pending["proposed_text"]).strip():
            batch = _status_batch(pending, session_id, "approved", origin_trace_id, now)
            batch.audits.append(
                _audit(pending, session_id, "duplicate_noop", "duplicate_noop", str(target), now)
            )
            self._repository.commit(batch)
            return DecisionResult(
                _append(answer, _approved_note(language, pending["location_key"])),
                None,
                "duplicate_noop",
            )
        new_id = str(uuid4())
        batch = _status_batch(pending, session_id, "approved", origin_trace_id, now)
        batch.supersede.append(
            {
                "memory_id": str(target),
                "superseded_by_memory_id": new_id,
                "updated_at": now,
            }
        )
        batch.memories.append(
            _memory_from_proposal(
                pending,
                new_id,
                version=int(current["version"]) + 1,
                supersedes=str(target),
                now=now,
            )
        )
        batch.consolidations.append(
            _consolidation(pending, "superseded", str(target), new_id, now)
        )
        batch.audits.append(
            _audit(pending, session_id, "approved", "superseded", new_id, now)
        )
        self._repository.commit(batch)
        return DecisionResult(
            _append(answer, _approved_note(language, pending["location_key"])),
            None,
            "approved",
        )

    def _reject(
        self,
        pending: dict[str, Any],
        session_id: str,
        origin_trace_id: str,
        question: str,
        answer: str,
        language: str,
        now: datetime,
    ) -> DecisionResult:
        if _REJECT.search(question) is None and not _clear_reject(question):
            return self._ambiguous(pending, session_id, origin_trace_id, answer, language, now)
        already = self._repository.find_proposal(session_id, str(pending["proposal_id"]))
        if already is not None and already["status"] == "rejected":
            return DecisionResult(answer, None, "duplicate_noop")
        batch = _status_batch(pending, session_id, "rejected", origin_trace_id, now, outcome="reject")
        batch.audits.append(
            _audit(pending, session_id, "rejected", "rejected", None, now)
        )
        self._repository.commit(batch)
        return DecisionResult(_append(answer, _rejected_note(language)), None, "rejected")

    def _edit(
        self,
        pending: dict[str, Any],
        session_id: str,
        origin_trace_id: str,
        question: str,
        answer: str,
        language: str,
        now: datetime,
        revision: dict[str, Any] | None,
    ) -> DecisionResult:
        if not isinstance(revision, dict):
            return self._ambiguous(pending, session_id, origin_trace_id, answer, language, now)
        try:
            fact = require_fact(str(revision.get("fact_text") or ""))
            category = require_category(str(revision.get("category") or pending["category"]))
            display = require_display(str(revision.get("subject") or pending["subject_display"]))
            key = subject_key(display)
            location_key = resolve_location(
                str(revision.get("location") or pending["location_key"])
            )
        except (InvalidMemory, ProhibitedMemory, AmbiguousLocation, UnknownLocation):
            return DecisionResult(answer, _public(pending), "refused")
        if key != pending["subject_key"] or category != pending["category"]:
            return DecisionResult(answer, _public(pending), "refused")
        if location_key != pending["location_key"]:
            return DecisionResult(answer, _public(pending), "refused")
        if fact == str(pending["proposed_text"]).strip():
            return self._ambiguous(pending, session_id, origin_trace_id, answer, language, now)
        new_id = str(uuid4())
        batch = _status_batch(pending, session_id, "edited", origin_trace_id, now, outcome="edit")
        row = {
            "proposal_id": new_id,
            "session_id": session_id,
            "operation": pending["operation"],
            "location_key": location_key,
            "category": category,
            "subject_key": key,
            "subject_display": display,
            "proposed_text": fact,
            "language": language,
            "rationale": _rationale(revision.get("rationale")),
            "target_memory_id": pending.get("target_memory_id"),
            "verification_status": "unverified",
            "verification_ref": _provenance(revision.get("verification_ref"))
            or pending.get("verification_ref"),
            "status": "pending",
            "supersedes_proposal_id": pending["proposal_id"],
            "origin_trace_id": origin_trace_id,
            "created_at": now,
            "updated_at": now,
            "pending_until": now + timedelta(days=PENDING_DAYS),
        }
        batch.proposals.append(row)
        batch.audits.append(
            _audit(row, session_id, "edited", "pending", None, now, reason="revised")
        )
        self._repository.commit(batch)
        note = confirmation(language, location_key, fact)
        return DecisionResult(_append(answer, note), _public(row), "edited")

    def _ambiguous(
        self,
        pending: dict[str, Any],
        session_id: str,
        origin_trace_id: str,
        answer: str,
        language: str,
        now: datetime,
    ) -> DecisionResult:
        batch = Batch()
        batch.decisions.append(
            {
                "decision_id": str(uuid4()),
                "proposal_id": pending["proposal_id"],
                "session_id": session_id,
                "actor_id": None,
                "actor_type": _ACTOR_TYPE,
                "outcome": "ambiguous",
                "trace_id": origin_trace_id,
                "decided_at": now,
            }
        )
        batch.audits.append(
            _audit(pending, session_id, "ambiguous", "pending", None, now)
        )
        self._repository.commit(batch)
        return DecisionResult(
            _append(answer, clarification(language)),
            _public(pending),
            "ambiguous",
        )

    def _discard(
        self,
        pending: dict[str, Any],
        session_id: str,
        origin_trace_id: str,
        answer: str,
        now: datetime,
    ) -> DecisionResult:
        batch = _status_batch(pending, session_id, "discarded", origin_trace_id, now, outcome="discard")
        batch.audits.append(
            _audit(pending, session_id, "discarded", "discarded", None, now)
        )
        self._repository.commit(batch)
        return DecisionResult(answer, None, "discarded")


def decision_store() -> DecisionStore:
    return DecisionStore(PostgresMemoryRepository())


def _status_batch(
    pending: dict[str, Any],
    session_id: str,
    status: str,
    origin_trace_id: str,
    now: datetime,
    *,
    outcome: str | None = None,
) -> Batch:
    batch = Batch()
    batch.proposal_updates.append(
        {
            "proposal_id": pending["proposal_id"],
            "session_id": session_id,
            "expected_status": "pending",
            "status": status,
            "updated_at": now,
        }
    )
    batch.decisions.append(
        {
            "decision_id": str(uuid4()),
            "proposal_id": pending["proposal_id"],
            "session_id": session_id,
            "actor_id": None,
            "actor_type": _ACTOR_TYPE,
            "outcome": outcome or ("approve" if status == "approved" else status),
            "trace_id": origin_trace_id,
            "decided_at": now,
        }
    )
    return batch


def _memory_from_proposal(
    pending: dict[str, Any],
    memory_id: str,
    *,
    version: int,
    supersedes: str | None,
    now: datetime,
) -> dict[str, Any]:
    review = (
        now + timedelta(days=90) if pending["category"] in REVIEWED_CATEGORIES else None
    )
    return {
        "memory_id": memory_id,
        "location_key": pending["location_key"],
        "category": pending["category"],
        "subject_key": pending["subject_key"],
        "subject_display": pending["subject_display"],
        "fact_text": pending["proposed_text"],
        "language": pending["language"],
        "status": "active",
        "verification_status": "unverified",
        "verification_ref": pending.get("verification_ref"),
        "verification_process": None,
        "verification_updated_at": None,
        "proposal_id": pending["proposal_id"],
        "origin_trace_id": pending["origin_trace_id"],
        "approved_session_id": pending["session_id"],
        "actor_id": None,
        "actor_type": _ACTOR_TYPE,
        "approved_at": now,
        "created_at": now,
        "updated_at": now,
        "version": version,
        "supersedes_memory_id": supersedes,
        "superseded_by_memory_id": None,
        "review_due_at": review,
        "expires_at": None,
    }


def _consolidation(
    pending: dict[str, Any],
    action: str,
    source_memory_id: str | None,
    result_memory_id: str | None,
    now: datetime,
) -> dict[str, Any]:
    return {
        "consolidation_id": str(uuid4()),
        "location_key": pending["location_key"],
        "category": pending["category"],
        "subject_key": pending["subject_key"],
        "trigger": "approval",
        "action": action,
        "source_memory_id": source_memory_id,
        "result_memory_id": result_memory_id,
        "proposal_id": pending["proposal_id"],
        "started_at": now,
        "finished_at": now,
    }


def _audit(
    pending: dict[str, Any],
    session_id: str,
    event_type: str,
    outcome: str,
    memory_id: str | None,
    now: datetime,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "event_id": str(uuid4()),
        "occurred_at": now,
        "event_type": event_type,
        "proposal_id": pending["proposal_id"],
        "memory_id": memory_id,
        "session_id": session_id,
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


def _append(answer: str, note: str) -> str:
    if note in answer:
        return answer
    return f"{answer.rstrip()}\n\n{note}"


def _approved_note(language: str, location: str) -> str:
    if language == "es":
        return f"Guardé ese dato para {location}. Sigue sin verificación independiente."
    return f"I saved that for {location}. It remains unverified."


def _rejected_note(language: str) -> str:
    if language == "es":
        return "No guardaré esa propuesta."
    return "I will not save that proposal."


def _clear_reject(question: str) -> bool:
    folded = question.strip().casefold()
    return folded in {"no", "no.", "no!", "reject", "rejected"}


def _rationale(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return "The manager revised the operational fact."
    return value.strip()[:400]


def _provenance(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 120:
        return None
    return cleaned
