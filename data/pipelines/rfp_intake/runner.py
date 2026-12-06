"""Background RFP intake runner entrypoint.

Phase 3 runs convert → metadata → metrics and persists each step. The ticket
stays ``analyzing`` until the Phase 4 agent graph advances it. The runner
always opens its own SQLModel session and never reuses a request session.

On unhandled failure the ticket stays ``analyzing`` and records
``pipeline_error`` / ``pipeline_failed_at``.
"""

from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlmodel import select

from .convert import ConversionError, convert_ticket_pdf
from .db import reset_engine, session
from .metadata import extract_metadata
from .metrics import compute_readability_scores
from .models import RfpMetadata, Ticket
from .storage import absolute_pdf_path, repo_root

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
    """Convert PDF → extract metadata → readability; stay on analyzing."""
    with session() as db:
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).first()
        if ticket is None:
            raise LookupError(f"ticket {ticket_id} not found")
        pdf_path = repo_root() / ticket.raw_pdf_path
        if not pdf_path.is_file():
            pdf_path = absolute_pdf_path(ticket_id)
        if not pdf_path.is_file():
            raise ConversionError(f"PDF missing for ticket {ticket_id}")

    markdown_rel = convert_ticket_pdf(ticket_id, pdf_path=pdf_path)
    when = _utcnow()
    with session() as db:
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).one()
        ticket.markdown_path = markdown_rel
        ticket.updated_at = when
        ticket.pipeline_error = None
        ticket.pipeline_failed_at = None
        db.add(ticket)
        db.commit()

    markdown_body = (repo_root() / markdown_rel).read_text(encoding="utf-8")
    extracted = extract_metadata(markdown_body)
    with session() as db:
        existing = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).first()
        if existing is None:
            meta = RfpMetadata.create(
                ticket_id=ticket_id,
                client_name=extracted.client_name,
                location=extracted.location,
                service_type=extracted.service_type,
                scope=extracted.scope,
                deadline=extracted.deadline,
                budget_range=extracted.budget_range,
            )
            db.add(meta)
        else:
            existing.client_name = extracted.client_name
            existing.location = extracted.location
            existing.service_type = extracted.service_type
            existing.scope = extracted.scope
            existing.deadline = extracted.deadline
            existing.budget_range = extracted.budget_range
            db.add(existing)
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).one()
        ticket.updated_at = _utcnow()
        db.add(ticket)
        db.commit()

    scores = compute_readability_scores(markdown_body)
    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one()
        meta.readability_scores = scores
        db.add(meta)
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).one()
        ticket.updated_at = _utcnow()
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
