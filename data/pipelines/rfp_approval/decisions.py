"""Write department approval decisions and attributed manual annual values.

Does not change ticket status, run arbitration, or synthesize a final document.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_approval.config import CEO_NAME
from data.pipelines.rfp_approval.models import (
    RECORDED_DECISIONS,
    ApprovalDecision,
    ManualAnnualValueRow,
)
from data.pipelines.rfp_approval.value import (
    AnnualValueEstimate,
    ManualAnnualValue,
    estimate_annual_value,
)
from data.pipelines.rfp_intake.constants import (
    DEPARTMENTS,
    DomainConstraintError,
    assert_department_id,
)
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _note(comment: str | None) -> str | None:
    if isinstance(comment, str) and comment.strip():
        return comment.strip()
    return None


def record_department_decision(
    ticket_id: UUID,
    department_id: str,
    decision: str,
    actor: str,
    comment: str | None = None,
    *,
    at: datetime | None = None,
) -> ApprovalDecision:
    """Append a decision and store it on the department section.

    ``actor`` must be that department's BRIEFING owner. ``approver`` and
    ``approved_at`` are set from the actor and the decision timestamp for
    approval, rejection, and change request alike.
    """
    department = assert_department_id(department_id)
    owner = DEPARTMENTS[department].owner
    if actor != owner:
        raise DomainConstraintError(
            f"actor {actor!r} cannot decide for {department}; owner is {owner}"
        )
    if decision not in RECORDED_DECISIONS:
        raise DomainConstraintError(
            f"invalid decision {decision!r}; expected one of {sorted(RECORDED_DECISIONS)}"
        )
    when = at or _utcnow()
    with session() as db:
        section = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department,
            )
        ).one_or_none()
        if section is None:
            raise DomainConstraintError(
                f"no {department} section for ticket {ticket_id}"
            )
        row = ApprovalDecision.create(
            ticket_id=ticket_id,
            department_id=department,
            decision=decision,
            actor=actor,
            comment=_note(comment),
            created_at=when,
        )
        db.add(row)
        section.approval_status = decision
        section.approver = actor
        section.approved_at = when
        db.add(section)
        db.commit()
        db.refresh(row)
        return row


def record_ceo_decision(
    ticket_id: UUID,
    decision: str,
    comment: str | None = None,
    *,
    at: datetime | None = None,
) -> ApprovalDecision:
    """Append a CEO decision. Does not write a department section."""
    if decision not in RECORDED_DECISIONS:
        raise DomainConstraintError(
            f"invalid decision {decision!r}; expected one of {sorted(RECORDED_DECISIONS)}"
        )
    when = at or _utcnow()
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one_or_none()
        if ticket is None:
            raise DomainConstraintError(f"no ticket {ticket_id}")
        row = ApprovalDecision.create(
            ticket_id=ticket_id,
            department_id=None,
            decision=decision,
            actor=CEO_NAME,
            comment=_note(comment),
            created_at=when,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row


def record_manual_annual_value(
    ticket_id: UUID,
    amount_usd: Decimal,
    *,
    at: datetime | None = None,
) -> ManualAnnualValueRow:
    """Append Camila Ospina's manual USD/year figure. Does not invent a number."""
    owner = DEPARTMENTS["marketing"].owner
    if amount_usd is None or amount_usd < 0:
        raise DomainConstraintError(
            "manual annual value must be a non-negative USD amount"
        )
    when = at or _utcnow()
    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one_or_none()
        if meta is None:
            raise DomainConstraintError(f"no metadata for ticket {ticket_id}")
        row = ManualAnnualValueRow.create(
            ticket_id=ticket_id,
            amount_usd=amount_usd,
            actor=owner,
            recorded_at=when,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row


def estimate_ticket_annual_value(ticket_id: UUID) -> AnnualValueEstimate:
    """Parse the stored budget, else the latest manual value from the ticket owner."""
    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one_or_none()
        rows = list(
            db.exec(
                select(ManualAnnualValueRow).where(
                    ManualAnnualValueRow.ticket_id == ticket_id
                )
            ).all()
        )
    budget = None if meta is None else meta.budget_range
    manual = None
    if rows:
        latest = max(rows, key=lambda item: item.recorded_at)
        manual = ManualAnnualValue(amount_usd=latest.amount_usd, actor=latest.actor)
    return estimate_annual_value(budget, manual=manual)
