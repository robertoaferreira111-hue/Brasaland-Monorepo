"""Write department approval decisions and attributed manual annual values.

Decision writers do not compile a document. A manual value re-runs the
coordinator when a database url is passed, and a ready ticket may then
complete. A ticket already in ``done`` refuses further decision writes.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from data.pipelines.rfp_approval.config import ARBITRATION_ACTOR, CEO_NAME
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


DONE_REFUSAL = "ticket is done; further approval changes are refused"


def ticket_status(ticket_id: UUID) -> str | None:
    with session() as db:
        row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one_or_none()
        if row is None:
            return None
        return row.status


def ensure_ticket_mutable(ticket_id: UUID) -> None:
    """Refuse department, arbitration, CEO, and manual-value writes after done."""
    if ticket_status(ticket_id) == "done":
        raise DomainConstraintError(DONE_REFUSAL)


def _note(comment: str | None) -> str | None:
    if isinstance(comment, str) and comment.strip():
        return comment.strip()
    return None


def department_decision_key(
    ticket_id: UUID,
    department_id: str,
    decision: str,
    *,
    comment: str | None,
    draft: str,
    change_rounds: int,
) -> str:
    """Stable key for one decision against one draft version.

    A replay of the same node produces the same key. A later decision on a
    new draft, a new change round, or a different comment does not.
    """
    draft_hash = hashlib.sha256((draft or "").encode()).hexdigest()
    comment_hash = hashlib.sha256((comment or "").strip().encode()).hexdigest()[:16]
    return (
        f"{ticket_id}:{department_id}:{change_rounds}:"
        f"{draft_hash}:{decision}:{comment_hash}"
    )


def record_department_decision(
    ticket_id: UUID,
    department_id: str,
    decision: str,
    actor: str,
    comment: str | None = None,
    *,
    at: datetime | None = None,
    idempotency_key: str | None = None,
) -> ApprovalDecision:
    """Append a decision and store it on the department section.

    ``actor`` must be that department's BRIEFING owner. ``approver`` and
    ``approved_at`` are set from the actor and the decision timestamp for
    approval, rejection, and change request alike.

    When ``idempotency_key`` is set, a second call with that key returns the
    existing row and does not write another one.
    """
    ensure_ticket_mutable(ticket_id)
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
        if idempotency_key:
            existing = db.exec(
                select(ApprovalDecision).where(
                    ApprovalDecision.idempotency_key == idempotency_key
                )
            ).one_or_none()
            if existing is not None:
                return existing
        row = ApprovalDecision.create(
            ticket_id=ticket_id,
            department_id=department,
            decision=decision,
            actor=actor,
            comment=_note(comment),
            idempotency_key=idempotency_key,
            created_at=when,
        )
        db.add(row)
        section.approval_status = decision
        section.approver = actor
        section.approved_at = when
        db.add(section)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if not idempotency_key:
                raise
            existing = db.exec(
                select(ApprovalDecision).where(
                    ApprovalDecision.idempotency_key == idempotency_key
                )
            ).one()
            return existing
        db.refresh(row)
        return row


def record_ceo_decision(
    ticket_id: UUID,
    decision: str,
    comment: str | None = None,
    *,
    at: datetime | None = None,
    annual_value_usd: Decimal | None = None,
    idempotency_key: str | None = None,
) -> ApprovalDecision:
    """Append a CEO decision. Does not write a department section.

    ``annual_value_usd`` is the figure the decision was given for. A later
    estimate that differs from it does not reuse this row.
    """
    ensure_ticket_mutable(ticket_id)
    if decision not in RECORDED_DECISIONS:
        raise DomainConstraintError(
            f"invalid decision {decision!r}; expected one of {sorted(RECORDED_DECISIONS)}"
        )
    when = at or _utcnow()
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one_or_none()
        if ticket is None:
            raise DomainConstraintError(f"no ticket {ticket_id}")
        if idempotency_key:
            existing = db.exec(
                select(ApprovalDecision).where(
                    ApprovalDecision.idempotency_key == idempotency_key
                )
            ).one_or_none()
            if existing is not None:
                return existing
        row = ApprovalDecision.create(
            ticket_id=ticket_id,
            department_id=None,
            decision=decision,
            actor=CEO_NAME,
            comment=_note(comment),
            idempotency_key=idempotency_key,
            annual_value_usd=annual_value_usd,
            created_at=when,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            if not idempotency_key:
                raise
            existing = db.exec(
                select(ApprovalDecision).where(
                    ApprovalDecision.idempotency_key == idempotency_key
                )
            ).one()
            return existing
        db.refresh(row)
        return row


def record_arbitration_decision(
    ticket_id: UUID,
    department_id: str,
    comment: str,
    *,
    trigger_id: str,
    arbiter: str,
    idempotency_key: str,
    at: datetime | None = None,
) -> ApprovalDecision:
    """Force ``changes_requested`` without impersonating the department owner.

    The actor is the arbitration node. The comment names the trigger and the
    designated arbiter. Prior decision rows stay in the table.
    """
    ensure_ticket_mutable(ticket_id)
    department = assert_department_id(department_id)
    if trigger_id not in comment or arbiter not in comment:
        raise DomainConstraintError(
            "arbitration comment must name the trigger and the designated arbiter"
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
        existing = db.exec(
            select(ApprovalDecision).where(
                ApprovalDecision.idempotency_key == idempotency_key
            )
        ).one_or_none()
        if existing is not None:
            return existing
        row = ApprovalDecision.create(
            ticket_id=ticket_id,
            department_id=department,
            decision="changes_requested",
            actor=ARBITRATION_ACTOR,
            comment=_note(comment),
            idempotency_key=idempotency_key,
            created_at=when,
        )
        db.add(row)
        section.approval_status = "changes_requested"
        section.approver = ARBITRATION_ACTOR
        section.approved_at = when
        db.add(section)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.exec(
                select(ApprovalDecision).where(
                    ApprovalDecision.idempotency_key == idempotency_key
                )
            ).one()
            return existing
        db.refresh(row)
        return row


def record_manual_annual_value(
    ticket_id: UUID,
    amount_usd: Decimal,
    *,
    at: datetime | None = None,
    database_url: str | None = None,
    chat: Any | None = None,
) -> ManualAnnualValueRow:
    """Append Camila Ospina's manual USD/year figure. Does not invent a number."""
    ensure_ticket_mutable(ticket_id)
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
        stored = row
    if database_url:
        from data.pipelines.rfp_approval.coordinator import run_coordinator

        run_coordinator(ticket_id, database_url=database_url, chat=chat)
    return stored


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
