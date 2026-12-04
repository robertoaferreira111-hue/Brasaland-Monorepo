"""Explicit read and write interface for operational memory.

Callers pass a finished fact. This module does not read agent answers and does
not append text to MANAGER_SYSTEM. Retrieval is by restaurant, category, and
subject. The approved design has no semantic index.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import uuid4

from services.agent.memory.locations import AmbiguousLocation, UnknownLocation, resolve_location
from services.agent.memory.models import (
    Batch,
    DuplicateActiveMemory,
    InvalidMemory,
    MemoryNotFound,
    MemoryRecord,
    ProhibitedMemory,
    WriteResult,
    record_from_row,
)
from services.agent.memory.postgres import PostgresMemoryRepository
from services.agent.memory.validation import (
    REVIEWED_CATEGORIES,
    require_category,
    require_display,
    require_fact,
    require_language,
    require_session,
    require_trace,
    require_verification,
    subject_key,
)
from services.agent.memory.verification import (
    AUTHORIZED_VERIFICATION_PROCESS,
    cited_manual,
    manual_reference,
    require_reconfirmation,
)

_ACTOR_TYPE = "unauthenticated_session"
_RATIONALE = "explicit memory interface"


class MemoryRepository(Protocol):
    def find_active(
        self, location_key: str, category: str, subject_key: str
    ) -> dict[str, Any] | None: ...

    def list_active(
        self,
        location_key: str,
        category: str | None,
        subject_key: str | None,
    ) -> list[dict[str, Any]]: ...

    def get(self, memory_id: str) -> dict[str, Any] | None: ...

    def commit(self, batch: Batch) -> None: ...


class MemoryStore:
    """Persistent operational facts. One repository call commits or does nothing."""

    def __init__(self, repository: MemoryRepository | None = None) -> None:
        self._repository = repository if repository is not None else PostgresMemoryRepository()

    def create(
        self,
        *,
        session_id: str,
        origin_trace_id: str,
        location: str,
        category: str,
        subject: str,
        fact_text: str,
        language: str,
        verification_ref: str | None = None,
        verification_status: str = "unverified",
    ) -> WriteResult:
        try:
            draft = _draft(
                session_id=session_id,
                origin_trace_id=origin_trace_id,
                location=location,
                category=category,
                subject=subject,
                fact_text=fact_text,
                language=language,
                verification_ref=verification_ref,
                verification_status=verification_status,
            )
        except (AmbiguousLocation, UnknownLocation) as exc:
            self._refuse_unresolved(session_id, origin_trace_id, exc.reason)
            raise
        self._screen(draft)
        existing = self._repository.find_active(
            draft.location_key, draft.category, draft.subject_key
        )
        if existing is not None:
            if _same_fact(existing, draft):
                return WriteResult(record_from_row(existing), "duplicate_noop")
            raise DuplicateActiveMemory(str(existing["memory_id"]))
        now = _now()
        proposal_id = str(uuid4())
        memory_id = str(uuid4())
        batch = Batch()
        batch.proposals.append(_proposal(draft, proposal_id, "create", None, now))
        batch.decisions.append(_decision(draft, proposal_id, now))
        batch.memories.append(
            _memory_row(draft, memory_id, proposal_id, version=1, supersedes=None, now=now)
        )
        batch.consolidations.append(
            _consolidation(draft, "created", None, memory_id, proposal_id, now)
        )
        batch.audits.append(
            _audit(draft, "approved", "created", proposal_id, memory_id, now)
        )
        self._repository.commit(batch)
        stored = self._repository.get(memory_id)
        if stored is None:
            return WriteResult(
                record_from_row(batch.memories[0]),
                "created",
            )
        return WriteResult(record_from_row(stored), "created")

    def get(self, memory_id: str) -> MemoryRecord | None:
        row = self._repository.get(memory_id)
        if row is None:
            return None
        return record_from_row(row)

    def retrieve(
        self,
        location: str,
        *,
        category: str | None = None,
        subject: str | None = None,
    ) -> list[MemoryRecord]:
        """Active, unexpired rows for one restaurant. Read-only; never writes."""
        location_key = resolve_location(location)
        category_key = None if category is None else require_category(category)
        key = None if subject is None else subject_key(subject)
        rows = self._repository.list_active(location_key, category_key, key)
        return [record_from_row(row) for row in rows]

    def update(
        self,
        memory_id: str,
        *,
        session_id: str,
        origin_trace_id: str,
        fact_text: str,
        subject: str | None = None,
        language: str | None = None,
        verification_ref: str | None = None,
    ) -> WriteResult:
        return self.supersede(
            memory_id,
            session_id=session_id,
            origin_trace_id=origin_trace_id,
            fact_text=fact_text,
            subject=subject,
            language=language,
            verification_ref=verification_ref,
        )

    def supersede(
        self,
        memory_id: str,
        *,
        session_id: str,
        origin_trace_id: str,
        fact_text: str,
        subject: str | None = None,
        language: str | None = None,
        verification_ref: str | None = None,
    ) -> WriteResult:
        current = self._repository.get(memory_id)
        if current is None or current["status"] != "active":
            raise MemoryNotFound(memory_id)
        draft = _draft(
            session_id=session_id,
            origin_trace_id=origin_trace_id,
            location=current["location_key"],
            category=current["category"],
            subject=current["subject_display"] if subject is None else subject,
            fact_text=fact_text,
            language=current["language"] if language is None else language,
            verification_ref=verification_ref,
        )
        if subject_key(draft.subject_display) != current["subject_key"]:
            raise InvalidMemory("subject")
        self._screen(draft)
        if _same_fact(current, draft):
            return WriteResult(record_from_row(current), "duplicate_noop")
        now = _now()
        proposal_id = str(uuid4())
        new_id = str(uuid4())
        batch = Batch()
        batch.proposals.append(_proposal(draft, proposal_id, "supersede", memory_id, now))
        batch.decisions.append(_decision(draft, proposal_id, now))
        batch.memories.append(
            _memory_row(
                draft,
                new_id,
                proposal_id,
                version=int(current["version"]) + 1,
                supersedes=memory_id,
                now=now,
            )
        )
        batch.supersede.append(
            {
                "memory_id": memory_id,
                "superseded_by_memory_id": new_id,
                "updated_at": now,
            }
        )
        batch.consolidations.append(
            _consolidation(draft, "superseded", memory_id, new_id, proposal_id, now)
        )
        batch.audits.append(
            _audit(draft, "superseded", "superseded", proposal_id, new_id, now)
        )
        self._repository.commit(batch)
        stored = self._repository.get(new_id)
        if stored is None:
            return WriteResult(record_from_row(batch.memories[0]), "superseded")
        return WriteResult(record_from_row(stored), "superseded")

    def expire(
        self,
        memory_id: str,
        *,
        session_id: str,
        origin_trace_id: str,
    ) -> WriteResult:
        require_session(session_id)
        require_trace(origin_trace_id)
        current = self._repository.get(memory_id)
        if current is None or current["status"] != "active":
            raise MemoryNotFound(memory_id)
        now = _now()
        batch = Batch()
        batch.expire.append(
            {"memory_id": memory_id, "expires_at": now, "updated_at": now}
        )
        batch.consolidations.append(
            {
                "consolidation_id": str(uuid4()),
                "location_key": current["location_key"],
                "category": current["category"],
                "subject_key": current["subject_key"],
                "trigger": "review",
                "action": "expired",
                "source_memory_id": memory_id,
                "result_memory_id": None,
                "proposal_id": None,
                "started_at": now,
                "finished_at": now,
            }
        )
        batch.audits.append(
            {
                "event_id": str(uuid4()),
                "occurred_at": now,
                "event_type": "expired",
                "proposal_id": None,
                "memory_id": memory_id,
                "session_id": session_id,
                "actor_id": None,
                "actor_type": _ACTOR_TYPE,
                "outcome": "expired",
                "reason_code": None,
            }
        )
        self._repository.commit(batch)
        stored = self._repository.get(memory_id)
        if stored is None:
            raise MemoryNotFound(memory_id)
        return WriteResult(record_from_row(stored), "expired")

    def transition_verification(
        self,
        memory_id: str,
        *,
        session_id: str,
        origin_trace_id: str,
        verification_status: str,
        source_document: str | None = None,
        verification_process: str | None = None,
    ) -> WriteResult:
        """Move one active row to a higher verification state.

        `create` cannot call this. `unverified` becomes `source_supported` only
        when an authoritative manual states the stored fact. `verified` requires
        the named reconfirmation process and a second read of that same manual.
        """
        require_session(session_id)
        require_trace(origin_trace_id)
        current = self._repository.get(memory_id)
        if current is None or current["status"] != "active":
            raise MemoryNotFound(memory_id)
        if verification_status == "source_supported":
            if current["verification_status"] != "unverified":
                raise InvalidMemory("verification_transition")
            ref = manual_reference(source_document or "", current["fact_text"])
            process = None
            expected = "unverified"
            reason = "unverified_to_source_supported"
        elif verification_status == "verified":
            if current["verification_status"] != "source_supported":
                raise InvalidMemory("verification_transition")
            require_reconfirmation(verification_process)
            ref = manual_reference(cited_manual(current["verification_ref"]), current["fact_text"])
            process = AUTHORIZED_VERIFICATION_PROCESS
            expected = "source_supported"
            reason = "source_supported_to_verified"
        else:
            raise InvalidMemory("verification_status")
        now = _now()
        batch = Batch()
        batch.verify.append(
            {
                "memory_id": memory_id,
                "expected_status": expected,
                "verification_status": verification_status,
                "verification_ref": ref,
                "verification_process": process,
                "verification_updated_at": now,
                "updated_at": now,
            }
        )
        batch.audits.append(
            {
                "event_id": str(uuid4()),
                "occurred_at": now,
                "event_type": "verification_transition",
                "proposal_id": current["proposal_id"],
                "memory_id": memory_id,
                "session_id": session_id,
                "actor_id": None,
                "actor_type": _ACTOR_TYPE,
                "outcome": verification_status,
                "reason_code": reason,
            }
        )
        self._repository.commit(batch)
        stored = self._repository.get(memory_id)
        if stored is None:
            raise MemoryNotFound(memory_id)
        return WriteResult(record_from_row(stored), verification_status)

    def _screen(self, draft: _Draft) -> None:
        try:
            require_fact(draft.fact_text)
        except ProhibitedMemory as exc:
            self._repository.commit(
                _audit_only(
                    draft,
                    event_type="refused_prohibited",
                    outcome="refused",
                    memory_id=None,
                    reason_code=exc.reason,
                )
            )
            raise

    def _refuse_unresolved(self, session_id: str, origin_trace_id: str, reason: str) -> None:
        try:
            session = require_session(session_id)
            require_trace(origin_trace_id)
        except InvalidMemory:
            return
        now = _now()
        batch = Batch()
        batch.audits.append(
            {
                "event_id": str(uuid4()),
                "occurred_at": now,
                "event_type": "refused_location",
                "proposal_id": None,
                "memory_id": None,
                "session_id": session,
                "actor_id": None,
                "actor_type": _ACTOR_TYPE,
                "outcome": "refused",
                "reason_code": reason,
            }
        )
        self._repository.commit(batch)


class _Draft:
    def __init__(
        self,
        *,
        session_id: str,
        origin_trace_id: str,
        location_key: str,
        category: str,
        subject_key: str,
        subject_display: str,
        fact_text: str,
        language: str,
        verification_ref: str | None,
    ) -> None:
        self.session_id = session_id
        self.origin_trace_id = origin_trace_id
        self.location_key = location_key
        self.category = category
        self.subject_key = subject_key
        self.subject_display = subject_display
        self.fact_text = fact_text
        self.language = language
        self.verification_ref = verification_ref


def _draft(
    *,
    session_id: str,
    origin_trace_id: str,
    location: str,
    category: str,
    subject: str,
    fact_text: str,
    language: str,
    verification_ref: str | None,
    verification_status: str = "unverified",
) -> _Draft:
    session = require_session(session_id)
    trace = require_trace(origin_trace_id)
    category_key = require_category(category)
    language_key = require_language(language)
    require_verification(verification_status)
    display = require_display(subject)
    key = subject_key(display)
    location_key = resolve_location(location)
    text = fact_text.strip() if isinstance(fact_text, str) else fact_text
    if verification_ref is not None and (
        not isinstance(verification_ref, str) or len(verification_ref) > 120
    ):
        raise InvalidMemory("verification_ref")
    return _Draft(
        session_id=session,
        origin_trace_id=trace,
        location_key=location_key,
        category=category_key,
        subject_key=key,
        subject_display=display,
        fact_text=text if isinstance(text, str) else "",
        language=language_key,
        verification_ref=None if verification_ref is None else verification_ref.strip(),
    )


def _same_fact(row: dict[str, Any], draft: _Draft) -> bool:
    return (
        row["fact_text"].strip() == draft.fact_text
        and row["subject_display"] == draft.subject_display
        and row["language"] == draft.language
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _proposal(
    draft: _Draft,
    proposal_id: str,
    operation: str,
    target_memory_id: str | None,
    now: datetime,
) -> dict[str, Any]:
    return {
        "proposal_id": proposal_id,
        "session_id": draft.session_id,
        "operation": operation,
        "location_key": draft.location_key,
        "category": draft.category,
        "subject_key": draft.subject_key,
        "subject_display": draft.subject_display,
        "proposed_text": draft.fact_text,
        "language": draft.language,
        "rationale": _RATIONALE,
        "target_memory_id": target_memory_id,
        "verification_status": "unverified",
        "verification_ref": draft.verification_ref,
        "status": "approved",
        "supersedes_proposal_id": None,
        "origin_trace_id": draft.origin_trace_id,
        "created_at": now,
        "updated_at": now,
        "pending_until": now,
    }


def _decision(draft: _Draft, proposal_id: str, now: datetime) -> dict[str, Any]:
    return {
        "decision_id": str(uuid4()),
        "proposal_id": proposal_id,
        "session_id": draft.session_id,
        "actor_id": None,
        "actor_type": _ACTOR_TYPE,
        "outcome": "approve",
        "trace_id": draft.origin_trace_id,
        "decided_at": now,
    }


def _memory_row(
    draft: _Draft,
    memory_id: str,
    proposal_id: str,
    *,
    version: int,
    supersedes: str | None,
    now: datetime,
) -> dict[str, Any]:
    review = now + timedelta(days=90) if draft.category in REVIEWED_CATEGORIES else None
    return {
        "memory_id": memory_id,
        "location_key": draft.location_key,
        "category": draft.category,
        "subject_key": draft.subject_key,
        "subject_display": draft.subject_display,
        "fact_text": draft.fact_text,
        "language": draft.language,
        "status": "active",
        "verification_status": "unverified",
        "verification_ref": draft.verification_ref,
        "verification_process": None,
        "verification_updated_at": None,
        "proposal_id": proposal_id,
        "origin_trace_id": draft.origin_trace_id,
        "approved_session_id": draft.session_id,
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
    draft: _Draft,
    action: str,
    source_memory_id: str | None,
    result_memory_id: str | None,
    proposal_id: str | None,
    now: datetime,
) -> dict[str, Any]:
    return {
        "consolidation_id": str(uuid4()),
        "location_key": draft.location_key,
        "category": draft.category,
        "subject_key": draft.subject_key,
        "trigger": "approval",
        "action": action,
        "source_memory_id": source_memory_id,
        "result_memory_id": result_memory_id,
        "proposal_id": proposal_id,
        "started_at": now,
        "finished_at": now,
    }


def _audit(
    draft: _Draft,
    event_type: str,
    outcome: str,
    proposal_id: str | None,
    memory_id: str | None,
    now: datetime,
    reason_code: str | None = None,
) -> dict[str, Any]:
    return {
        "event_id": str(uuid4()),
        "occurred_at": now,
        "event_type": event_type,
        "proposal_id": proposal_id,
        "memory_id": memory_id,
        "session_id": draft.session_id,
        "actor_id": None,
        "actor_type": _ACTOR_TYPE,
        "outcome": outcome,
        "reason_code": reason_code,
    }


def _audit_only(
    draft: _Draft,
    *,
    event_type: str,
    outcome: str,
    memory_id: str | None,
    reason_code: str | None = None,
) -> Batch:
    batch = Batch()
    batch.audits.append(
        _audit(draft, event_type, outcome, None, memory_id, _now(), reason_code)
    )
    return batch
