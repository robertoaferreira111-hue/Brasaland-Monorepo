"""Append-only execution trace for the department approval graph.

Full drafts stay on ``department_sections``. A trace row stores the actor,
a bounded summary, and start/finish timestamps. ``ticket_trace`` returns one
ticket's rows in chronological order across departments.
"""

from __future__ import annotations

import hashlib
import itertools
import threading
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from data.pipelines.rfp_approval.models import ApprovalTrace
from data.pipelines.rfp_intake.db import session

_MAX_TEXT = 500
_DROP_TEXT_KEYS = {"draft", "draft_content", "markdown", "evaluation", "comment"}
AGENT_ID = "approval-graph"
_sequence = itertools.count(1)
_sequence_lock = threading.Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def draft_marker(draft: str | None) -> dict[str, Any]:
    text = draft or ""
    return {
        "draft_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "draft_length": len(text),
    }


def bound_summary(value: Any, *, depth: int = 0) -> Any:
    """Keep a trace summary small. Draft text is replaced by a hash and length."""
    if depth > 4:
        return {"truncated": True}
    if isinstance(value, str):
        if len(value) <= _MAX_TEXT:
            return value
        return {
            "sha256": hashlib.sha256(value.encode()).hexdigest(),
            "length": len(value),
        }
    if isinstance(value, dict):
        bounded: dict[str, Any] = {}
        for key, item in value.items():
            if key in _DROP_TEXT_KEYS and isinstance(item, str):
                bounded[f"{key}_sha256"] = hashlib.sha256(item.encode()).hexdigest()
                bounded[f"{key}_length"] = len(item)
                if key == "comment" and item.strip():
                    bounded["comment"] = item.strip()[:_MAX_TEXT]
            else:
                bounded[str(key)] = bound_summary(item, depth=depth + 1)
        return bounded
    if isinstance(value, list):
        return [bound_summary(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:_MAX_TEXT]


def _public(row: ApprovalTrace) -> dict[str, Any]:
    return {
        "trace_id": str(row.trace_id),
        "ticket_id": str(row.ticket_id),
        "department_id": row.department_id,
        "thread_id": row.thread_id,
        "node": row.node,
        "actor": row.actor,
        "status": row.status,
        "started_at": row.started_at.isoformat(),
        "finished_at": row.finished_at.isoformat(),
        "input_summary": row.input_summary,
        "output_summary": row.output_summary,
        "idempotency_key": row.idempotency_key,
    }


def append_trace(
    *,
    ticket_id: UUID,
    department_id: str,
    thread_id: str,
    node: str,
    actor: str,
    status: str,
    started_at: datetime,
    finished_at: datetime,
    input_summary: dict[str, Any],
    output_summary: dict[str, Any],
    idempotency_key: str,
) -> dict[str, Any]:
    """Insert one node execution, or return the row already stored for this key."""
    with session() as db:
        existing = db.exec(
            select(ApprovalTrace).where(ApprovalTrace.idempotency_key == idempotency_key)
        ).one_or_none()
        if existing is not None:
            return _public(existing)
        with _sequence_lock:
            sequence = next(_sequence)
        stored_input = bound_summary(input_summary)
        if isinstance(stored_input, dict):
            stored_input = {**stored_input, "sequence": sequence}
        row = ApprovalTrace.create(
            ticket_id=ticket_id,
            department_id=department_id,
            thread_id=thread_id,
            node=node,
            actor=actor,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            input_summary=stored_input,
            output_summary=bound_summary(output_summary),
            idempotency_key=idempotency_key,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.exec(
                select(ApprovalTrace).where(ApprovalTrace.idempotency_key == idempotency_key)
            ).one()
            return _public(existing)
        db.refresh(row)
        return _public(row)


def ticket_trace(ticket_id: UUID) -> list[dict[str, Any]]:
    """Return department and coordinator traces for this ticket, oldest first."""
    with session() as db:
        rows = db.exec(
            select(ApprovalTrace).where(ApprovalTrace.ticket_id == ticket_id)
        ).all()
        ordered = sorted(
            rows,
            key=lambda row: (
                row.started_at,
                int((row.input_summary or {}).get("sequence") or 0),
                str(row.trace_id),
            ),
        )
        return [_public(row) for row in ordered]


def comment_fingerprint(comment: str | None) -> str:
    """Short stable hash of a human comment. Empty and whitespace-only match."""
    return hashlib.sha256((comment or "").strip().encode()).hexdigest()[:16]


def trace_key(ticket_id: str, department_id: str, *parts: object) -> str:
    return ":".join([ticket_id, department_id, *[str(part) for part in parts]])


def resume_trace_key(
    ticket_id: str,
    department_id: str,
    change_rounds: int,
    draft_sha256: str,
    decision: object,
    comment: str | None,
) -> str:
    """One resume row per decision verb, draft, round, and comment.

    The same verb on the same draft and round with a different comment is a
    different execution and must not reuse the earlier trace row.
    """
    return trace_key(
        ticket_id,
        department_id,
        "present",
        "resume",
        change_rounds,
        draft_sha256,
        decision,
        comment_fingerprint(comment),
    )
