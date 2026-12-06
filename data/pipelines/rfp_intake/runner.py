"""Background RFP intake runner entrypoint.

Phase 2 ships a stub that does not advance ticket status. Real conversion and
agent work land in later phases. The runner always opens its own SQLModel
session and never reuses a request-scoped session.

Design decision: on unhandled failure the ticket stays ``analyzing`` and
records ``pipeline_error`` / ``pipeline_failed_at`` so GET can surface the
crash without inventing a new Part 1 status.
"""

from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone
from uuid import UUID

from sqlmodel import select

from .db import reset_engine, session
from .models import Ticket

logger = logging.getLogger("brasaland.rfp_intake.runner")


def process_intake(ticket_id: UUID) -> None:
    """Run intake work for one ticket.

    Stub until Phase 4: no status transition, no PDF conversion.
    """
    del ticket_id


def _record_failure(ticket_id: UUID, exc: BaseException) -> None:
    message = f"{type(exc).__name__}: {exc}"
    when = datetime.now(timezone.utc)
    with session() as db:
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).first()
        if ticket is None:
            logger.error("RFP ticket %s missing while recording failure", ticket_id)
            return
        # Stay on analyzing — Part 1 has no failed status.
        ticket.pipeline_error = message[:4000]
        ticket.pipeline_failed_at = when
        ticket.updated_at = when
        db.add(ticket)
        db.commit()


def run_intake(ticket_id: UUID) -> None:
    """Entrypoint for BackgroundTasks / workers: own session, truthful errors."""
    reset_engine()
    try:
        process_intake(ticket_id)
    except Exception as exc:  # noqa: BLE001 — surface any pipeline crash
        logger.exception("RFP intake failed for ticket %s", ticket_id)
        try:
            _record_failure(ticket_id, exc)
        except Exception:  # noqa: BLE001
            logger.exception(
                "Could not persist pipeline_error for ticket %s\n%s",
                ticket_id,
                traceback.format_exc(),
            )
            raise
