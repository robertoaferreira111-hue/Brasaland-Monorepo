"""Background RFP intake runner entrypoint.

Invokes the dedicated ``rfp_intake`` LangGraph: intake_processing → classifier →
(orchestrator | end). The runner always opens its own SQLModel sessions via
graph nodes and never reuses a request session.

On unhandled failure the ticket stays ``analyzing`` and records
``pipeline_error`` / ``pipeline_failed_at``.
"""

from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_response.reprocess import ReprocessRefused, refuse_reprocess

from .db import session
from .graph import get_rfp_intake_graph
from .models import Ticket

logger = logging.getLogger("brasaland.rfp_intake.runner")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _record_failure(ticket_id: UUID, exc: BaseException) -> None:
    message = f"{type(exc).__name__}: {exc}"
    when = _utcnow()
    with session() as db:
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).first()
        if ticket is None:
            logger.error("RFP ticket %s missing while recording failure", ticket_id)
            return
        ticket.pipeline_error = message[:4000]
        ticket.pipeline_failed_at = when
        ticket.updated_at = when
        db.add(ticket)
        db.commit()


def process_intake(ticket_id: UUID) -> None:
    """Run the full Phase 4a graph for one ticket.

    Refuses before the graph when the ticket has left ``intake_complete`` or
    already stores Part 2 drafts, so reprocess cannot delete those rows.
    """
    refuse_reprocess(ticket_id)
    graph = get_rfp_intake_graph()
    graph.invoke({"ticket_id": ticket_id})


def run_intake(ticket_id: UUID) -> None:
    """Entrypoint for the detached intake thread: own session, truthful errors.

    Must not dispose the process-wide SQLAlchemy engine; overlapping uploads
    still hold pooled connections. A reprocess refusal is not a pipeline
    failure: it is re-raised and ``pipeline_error`` is left unchanged.
    """
    try:
        process_intake(ticket_id)
    except ReprocessRefused:
        logger.error("RFP reprocess refused for ticket %s", ticket_id)
        raise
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
