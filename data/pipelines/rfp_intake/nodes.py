"""Distinct LangGraph node functions for rfp_intake (one role each)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_response.reprocess import assert_reprocess_allowed

from .agents.classifier import ClassifierResult, classify_document
from .agents.orchestrator import (
    OrchestratorResult,
    disagreement_notes,
    orchestrate,
)
from .agents.synthesizer import routing_payload, synthesize
from .agents.workers import run_department_worker
from .constants import suggested_contact_for
from .contradictions import find_worker_contradictions
from .convert import ConversionError, convert_ticket_pdf
from .db import session
from .metadata import extract_metadata
from .metrics import compute_readability_scores
from .models import DepartmentSection, RfpMetadata, Ticket
from .notifications import event_payload, notify_first_valid_rfp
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
        # Idempotent re-entry: clear prior terminal/error state before rebuild.
        if ticket.status in {"intake_complete", "discarded"}:
            ticket.set_part1_status("analyzing")
        ticket.pipeline_error = None
        ticket.pipeline_failed_at = None
        ticket.synthesizer_summary = None
        ticket.synthesizer_payload = None
        ticket.updated_at = _utcnow()
        db.add(ticket)
        db.commit()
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
    payload = None
    previously_confirmed = False
    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one()
        previously_confirmed = meta.classifier_is_rfp is True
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
        db.refresh(ticket)
        db.refresh(meta)
        if result.is_rfp and ticket.status == "analyzing":
            payload = event_payload(ticket, meta)
    if payload is not None:
        notify_first_valid_rfp(
            ticket_id=ticket_id,
            previously_confirmed=previously_confirmed,
            payload=payload,
        )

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
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        existing = list(
            db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id
                )
            ).all()
        )
        # Reprocess deletes these rows. Refuse first when Part 2 output is present.
        assert_reprocess_allowed(ticket, existing)

        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one()
        meta.departments_needed = selected
        meta.routing_notes = notes
        db.add(meta)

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
        "route": "workers",
    }


def workers_node(state: RfpIntakeState) -> dict[str, Any]:
    """Run applicable department workers in parallel; persist key_aspects.

    Partial-failure policy (deliberate): siblings still run and successful
    ``department_sections`` are kept, but **any** worker failure after retries
    raises so the ticket stays ``analyzing`` with ``pipeline_error`` naming the
    failed departments. ``intake_complete`` is never set on incomplete data —
    Marketing must not get a handoff that silently omits a required department.
    """
    ticket_id = _ticket_id(state)
    metadata = state.get("metadata") or {}
    workstreams = list(state.get("workstreams") or [])
    if not workstreams:
        raise LookupError(f"no workstreams for ticket {ticket_id}")

    def _one(ws: dict[str, Any]) -> dict[str, Any]:
        result = run_department_worker(
            department_id=ws["department_id"],
            prompt_context=ws["prompt_context"],
            section_refs=list(ws.get("section_refs") or []),
            metadata=metadata,
        )
        return result.model_dump()

    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, len(workstreams))) as pool:
        futures = {pool.submit(_one, ws): ws["department_id"] for ws in workstreams}
        for future in as_completed(futures):
            dept = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 — isolate sibling workers
                failures.append(
                    {
                        "department_id": dept,
                        "error": f"{type(exc).__name__}: {exc}"[:1000],
                    }
                )

    # Stable order matching workstreams.
    order = {ws["department_id"]: i for i, ws in enumerate(workstreams)}
    results.sort(key=lambda row: order.get(row["department_id"], 99))

    when = _utcnow()
    with session() as db:
        for row in results:
            section = db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id,
                    DepartmentSection.department_id == row["department_id"],
                )
            ).one()
            section.key_aspects = list(row.get("key_aspects") or [])
            section.open_questions = list(row.get("open_questions") or [])
            section.suggested_contact_role = row.get("suggested_contact_role")
            db.add(section)
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        ticket.updated_at = when
        db.add(ticket)
        db.commit()

    if failures:
        failed_ids = ", ".join(sorted(row["department_id"] for row in failures))
        detail = "; ".join(
            f"{row['department_id']}={row['error']}" for row in failures
        )
        raise RuntimeError(
            f"department workers failed [{failed_ids}]: {detail}"
        )

    contradictions = find_worker_contradictions(results)
    if contradictions:
        with session() as db:
            for row in results:
                section = db.exec(
                    select(DepartmentSection).where(
                        DepartmentSection.ticket_id == ticket_id,
                        DepartmentSection.department_id == row["department_id"],
                    )
                ).one()
                open_qs = list(section.open_questions or [])
                note = (
                    "Cross-worker contradiction surfaced; see "
                    "synthesizer_payload.contradictions"
                )
                if note not in open_qs:
                    open_qs.append(note)
                section.open_questions = open_qs
                db.add(section)
            db.commit()

    return {
        "worker_results": results,
        "worker_failures": [],
        "contradictions": contradictions,
        "route": "synthesizer",
    }


def synthesizer_node(state: RfpIntakeState) -> dict[str, Any]:
    """Marketing brief + Part 2 routing handoff; set intake_complete."""
    ticket_id = _ticket_id(state)
    metadata = state.get("metadata") or {}
    worker_results = list(state.get("worker_results") or [])
    contradictions = list(state.get("contradictions") or [])
    if not contradictions:
        contradictions = find_worker_contradictions(worker_results)
    readability = metadata.get("readability_scores")

    when = _utcnow()
    with session() as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one()
        synth_meta = {
            **metadata,
            "contradictions": contradictions,
            "classifier_confidence": meta.classifier_confidence,
            "client_name": meta.client_name or metadata.get("client_name"),
            "deadline": meta.deadline or metadata.get("deadline"),
        }
        result = synthesize(
            metadata=synth_meta,
            worker_results=worker_results,
            readability_scores=readability or meta.readability_scores,
            contradictions=contradictions,
        )
        payload = routing_payload(
            ticket_id=ticket_id,
            result=result,
            departments_needed=list(meta.departments_needed or []),
            classifier_confidence=meta.classifier_confidence,
            contradictions=contradictions,
        )
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        ticket.synthesizer_summary = result.summary
        ticket.synthesizer_payload = payload
        ticket.pipeline_error = None
        ticket.pipeline_failed_at = None
        ticket.set_part1_status("intake_complete", at=when)
        db.add(ticket)
        db.commit()

    return {
        "synthesizer": result.model_dump(),
        "route": "end",
    }


def route_after_classifier(state: RfpIntakeState) -> str:
    """Conditional edge target name."""
    return "orchestrator" if state.get("route") == "orchestrator" else "__end__"
