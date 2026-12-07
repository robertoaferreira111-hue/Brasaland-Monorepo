"""Package department drafts and evaluation results for the Part 3 handoff.

Builds assignment tickets from stored ``department_sections`` rows. Does not
write a final document and does not set ``waiting_for_approval`` or ``done``.
Capped or errored sections still ship.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket


def assignment_tickets(ticket_id: UUID) -> list[dict[str, Any]]:
    """Per-department handoff payloads for the API and Part 3.

    Shape::

        {
          "department": "<id>",
          "assigned_content": "<draft markdown>",
          "evaluation": { ... EvaluationResult including iterations ... },
          "approval_status": "pending"
        }
    """
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        payload = dict(ticket.synthesizer_payload or {})
        needed = list(
            (meta.departments_needed if meta is not None else None)
            or payload.get("departments_needed")
            or []
        )
        by_id = {row.department_id: row for row in sections}

    tickets: list[dict[str, Any]] = []
    order = needed or [row.department_id for row in sections]
    seen: set[str] = set()
    for department_id in order:
        row = by_id.get(department_id)
        if row is None or department_id in seen:
            continue
        seen.add(department_id)
        tickets.append(_one(row))
    for row in sections:
        if row.department_id in seen:
            continue
        if row.draft_content is None and row.evaluation_results is None:
            continue
        tickets.append(_one(row))
    return tickets


def _one(row: DepartmentSection) -> dict[str, Any]:
    evaluation = dict(row.evaluation_results or {})
    return {
        "department": row.department_id,
        "assigned_content": row.draft_content or "",
        "evaluation": evaluation,
        "approval_status": row.approval_status or "pending",
    }


def average_iterations(ticket_id: UUID) -> float | None:
    """Mean ``iterations`` across sections that stored an evaluation."""
    tickets = assignment_tickets(ticket_id)
    values: list[int] = []
    for item in tickets:
        evaluation = item.get("evaluation") or {}
        raw = evaluation.get("iterations")
        if isinstance(raw, int):
            values.append(raw)
    if not values:
        return None
    return sum(values) / len(values)


def part2_progress(
    ticket: Ticket,
    sections: list[DepartmentSection],
    *,
    stall_seconds: int,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Derived Part 2 view: running / complete / needs_review / stalled.

    Returns ``None`` when the ticket is not in a Part 2 status. Uses the same
    stall threshold as Part 1 analyzing tickets. No new columns.
    """
    from data.pipelines.rfp_intake.constants import PART2_STATUSES

    if ticket.status not in PART2_STATUSES:
        return None
    clock = now or datetime.now(timezone.utc)
    evaluations = [
        dict(row.evaluation_results or {})
        for row in sections
        if row.evaluation_results is not None
    ]
    finals = [item for item in evaluations if item.get("final")]
    avg: float | None = None
    if finals:
        values = [int(item.get("iterations") or 0) for item in finals]
        avg = sum(values) / len(values)

    active = [
        row
        for row in sections
        if row.draft_content is not None or row.evaluation_results is not None
    ]
    if ticket.status == "needs_human_review":
        state = "needs_review"
    elif (
        ticket.status == "under_evaluation"
        and active
        and len(finals) >= len(active)
        and all(item.get("overall_pass") for item in finals)
    ):
        state = "complete"
    else:
        started = (
            ticket.under_evaluation_at
            or ticket.drafting_at
            or ticket.updated_at
            or ticket.created_at
        )
        stalled = False
        if started is not None:
            stamp = started if started.tzinfo else started.replace(tzinfo=timezone.utc)
            stalled = (clock - stamp).total_seconds() >= stall_seconds
        state = "stalled" if stalled else "running"

    return {
        "state": state,
        "average_iterations": avg,
        "sections_final": len(finals),
        "sections_total": len(sections),
    }
