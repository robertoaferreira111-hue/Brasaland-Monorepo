"""Distinct LangGraph node functions for rfp_intake (one role each)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlmodel import select

from .agents.classifier import ClassifierResult, classify_document
from .agents.orchestrator import (
    OrchestratorResult,
    disagreement_notes,
    orchestrate,
)
from .constants import suggested_contact_for
from .convert import ConversionError, convert_ticket_pdf
from .db import session
from .metadata import extract_metadata
from .metrics import compute_readability_scores
from .models import DepartmentSection, RfpMetadata, Ticket
from .state import RfpIntakeState
from .storage import absolute_pdf_path, repo_root


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ticket_id(state: RfpIntakeState) -> UUID:
    value = state["ticket_id"]
    return value if isinstance(value, UUID) else UUID(str(value))


def intake_processing(state: RfpIntakeState) -> dict[str, Any]:
    """Convert PDF → metadata → readability; persist; stay analyzing."""
    ticket_id = _ticket_id(state)
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).first()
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
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        ticket.markdown_path = markdown_rel
        ticket.updated_at = when
        ticket.pipeline_error = None
        ticket.pipeline_failed_at = None
        db.add(ticket)
        db.commit()

    markdown_body = (repo_root() / markdown_rel).read_text(encoding="utf-8")
    extracted = extract_metadata(markdown_body)
    meta_payload = {
        "client_name": extracted.client_name,
        "location": extracted.location,
        "service_type": extracted.service_type,
        "scope": extracted.scope,
        "deadline": extracted.deadline,
        "budget_range": extracted.budget_range,
    }
    with session() as db:
        existing = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).first()
        if existing is None:
            db.add(RfpMetadata.create(ticket_id=ticket_id, **meta_payload))
        else:
            for key, value in meta_payload.items():
                setattr(existing, key, value)
            db.add(existing)
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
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
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        ticket.updated_at = _utcnow()
        db.add(ticket)
        db.commit()

    return {
        "markdown": markdown_body,
        "metadata": {**meta_payload, "readability_scores": scores},
    }


def classifier_node(state: RfpIntakeState) -> dict[str, Any]:
    """Hard gate: persist classifier fields; discard non-RFP; never invent."""
    ticket_id = _ticket_id(state)
    markdown = state.get("markdown") or ""
    metadata = state.get("metadata") or {}
    if not markdown:
        with session() as db:
            ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
            if not ticket.markdown_path:
                raise ConversionError("markdown_path missing before classifier")
            markdown = (repo_root() / ticket.markdown_path).read_text(encoding="utf-8")
            meta = db.exec(
                select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
            ).one()
            metadata = {
                "client_name": meta.client_name,
                "location": meta.location,
                "service_type": meta.service_type,
                "scope": meta.scope,
                "deadline": meta.deadline,
                "budget_range": meta.budget_range,
            }

    result: ClassifierResult = classify_document(markdown, metadata)
    when = _utcnow()
    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one()
        meta.classifier_is_rfp = result.is_rfp
        meta.classifier_confidence = result.confidence
        meta.classifier_reason = result.reason
        meta.classifier_detected_departments = list(result.detected_departments)
        db.add(meta)
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        if not result.is_rfp:
            ticket.set_part1_status("discarded", at=when)
        else:
            ticket.updated_at = when
        db.add(ticket)
        db.commit()

    return {
        "markdown": markdown,
        "metadata": metadata,
        "classifier": result.model_dump(),
        "route": "end" if not result.is_rfp else "orchestrator",
    }


def orchestrator_node(state: RfpIntakeState) -> dict[str, Any]:
    """Authoritative workstreams; persist DepartmentSection rows for Phase 4b."""
    ticket_id = _ticket_id(state)
    markdown = state["markdown"]
    metadata = state.get("metadata") or {}
    classifier = state.get("classifier") or {}
    hint = list(classifier.get("detected_departments") or [])

    result: OrchestratorResult = orchestrate(
        markdown, metadata, classifier_hint=hint
    )
    selected = [ws.department_id for ws in result.workstreams]
    notes = disagreement_notes(hint, selected)
    when = _utcnow()

    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one()
        meta.departments_needed = selected
        meta.routing_notes = notes
        db.add(meta)

        existing = list(
            db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id
                )
            ).all()
        )
        for row in existing:
            db.delete(row)
        db.flush()

        for ws in result.workstreams:
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket_id,
                    department_id=ws.department_id,
                    key_aspects=[],
                    open_questions=[],
                    suggested_contact_role=suggested_contact_for(ws.department_id),
                    section_refs=list(ws.section_refs),
                    prompt_context=ws.prompt_context,
                )
            )

        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        ticket.updated_at = when
        # Valid RFPs remain analyzing until Phase 4b workers/synthesizer.
        db.add(ticket)
        db.commit()

    return {
        "workstreams": [ws.model_dump() for ws in result.workstreams],
        "route": "end",
    }


def route_after_classifier(state: RfpIntakeState) -> str:
    """Conditional edge target name."""
    return "orchestrator" if state.get("route") == "orchestrator" else "__end__"
