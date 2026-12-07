"""Atomic start of Part 2: ``intake_complete`` → ``drafting``.

The transition is one ``UPDATE ... WHERE status = 'intake_complete'`` under
``SELECT ... FOR UPDATE``. A second caller either waits and then sees
``drafting``, or loses the ``WHERE`` clause, and is rejected with
``already_claimed``. Discarded, failed, stalled, and other non-ready tickets
get their own codes and are not updated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import text
from sqlmodel import select

from data.pipelines.rfp_intake.agents.synthesizer import ROUTING_NEXT_PART2
from data.pipelines.rfp_intake.constants import PART2_STATUSES
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import Ticket

CLAIM_LOCK_SQL = """
SELECT
    status,
    pipeline_error,
    analyzing_at,
    updated_at,
    created_at,
    synthesizer_payload->>'routing_next' AS routing_next
FROM rfp_intake.tickets
WHERE ticket_id = :ticket_id
FOR UPDATE
"""

CLAIM_UPDATE_SQL = """
UPDATE rfp_intake.tickets
SET status = 'drafting',
    drafting_at = :now,
    updated_at = :now
WHERE ticket_id = :ticket_id
  AND status = 'intake_complete'
  AND synthesizer_payload->>'routing_next' = :routing_next
  AND pipeline_error IS NULL
RETURNING ticket_id
"""


class ClaimRejected(RuntimeError):
    """Part 2 did not claim this ticket. ``code`` is stable for callers."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ClaimSnapshot:
    status: str
    routing_next: str | None
    pipeline_error: str | None
    analyzing_at: datetime | None
    updated_at: datetime | None
    created_at: datetime | None
    drafting_at: datetime | None = None
    updated_claim_at: datetime | None = None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def is_stalled(
    snapshot: ClaimSnapshot,
    *,
    now: datetime,
    stall_seconds: int,
) -> bool:
    """Same rule as GET /rfp: analyzing, no pipeline_error, age past the threshold."""
    if snapshot.status != "analyzing" or snapshot.pipeline_error:
        return False
    started = snapshot.analyzing_at or snapshot.updated_at or snapshot.created_at
    if started is None:
        return False
    return (now - _as_utc(started)).total_seconds() >= stall_seconds


def rejection(
    snapshot: ClaimSnapshot,
    *,
    now: datetime,
    stall_seconds: int,
) -> tuple[str, str] | None:
    """Return ``(code, message)`` when this row must not enter drafting."""
    status = snapshot.status
    if status == "discarded":
        return (
            "discarded",
            "ticket was discarded; Part 2 does not generate a proposal",
        )
    if snapshot.pipeline_error and status in {"analyzing", "intake_complete"}:
        return (
            "failed",
            "ticket intake failed; pipeline_error is set",
        )
    if is_stalled(snapshot, now=now, stall_seconds=stall_seconds):
        return (
            "stalled",
            "ticket is still analyzing past the stall threshold and has no pipeline_error",
        )
    if status in PART2_STATUSES:
        return (
            "already_claimed",
            f"ticket is already {status}; a second Part 2 start is refused",
        )
    if status != "intake_complete":
        return (
            "not_intake_complete",
            f"ticket status is {status}; Part 2 starts only from intake_complete",
        )
    if snapshot.routing_next != ROUTING_NEXT_PART2:
        return (
            "missing_routing_flag",
            "synthesizer_payload.routing_next is not proposal_generation_queue",
        )
    return None


def apply_claim(
    snapshot: ClaimSnapshot,
    *,
    now: datetime,
    stall_seconds: int,
) -> ClaimSnapshot:
    """Return the drafting snapshot, or raise ``ClaimRejected``."""
    refused = rejection(snapshot, now=now, stall_seconds=stall_seconds)
    if refused is not None:
        code, message = refused
        raise ClaimRejected(code, message)
    return ClaimSnapshot(
        status="drafting",
        routing_next=snapshot.routing_next,
        pipeline_error=snapshot.pipeline_error,
        analyzing_at=snapshot.analyzing_at,
        updated_at=snapshot.updated_at,
        created_at=snapshot.created_at,
        drafting_at=now,
        updated_claim_at=now,
    )


def _stall_seconds() -> int:
    from app.config import get_settings

    return int(get_settings().rfp_stall_threshold_seconds)


def claim_for_drafting(ticket_id: UUID) -> Ticket:
    """Claim one ticket for Part 2. Only one caller can win the update."""
    now = datetime.now(timezone.utc)
    stall_seconds = _stall_seconds()
    with session() as db:
        locked = (
            db.execute(text(CLAIM_LOCK_SQL), {"ticket_id": ticket_id})
            .mappings()
            .one_or_none()
        )
        if locked is None:
            raise ClaimRejected("not_found", f"ticket {ticket_id} does not exist")
        snapshot = ClaimSnapshot(
            status=str(locked["status"]),
            routing_next=locked["routing_next"],
            pipeline_error=locked["pipeline_error"],
            analyzing_at=locked["analyzing_at"],
            updated_at=locked["updated_at"],
            created_at=locked["created_at"],
        )
        claimed = apply_claim(snapshot, now=now, stall_seconds=stall_seconds)
        updated = db.execute(
            text(CLAIM_UPDATE_SQL),
            {
                "ticket_id": ticket_id,
                "now": claimed.drafting_at,
                "routing_next": ROUTING_NEXT_PART2,
            },
        ).first()
        if updated is None:
            db.rollback()
            raise ClaimRejected(
                "already_claimed",
                "ticket lost the intake_complete transition before drafting was stored",
            )
        db.commit()
        return db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
