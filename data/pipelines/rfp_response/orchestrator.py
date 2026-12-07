"""Start Part 2 drafts from a Part 1 ticket. Does not read or parse the PDF."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_intake.constants import suggested_contact_for
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
from data.pipelines.rfp_response.claim import claim_for_drafting
from data.pipelines.rfp_response.generators import marketing, operaciones, procurement, training
from data.pipelines.rfp_response.figures import FigureFinding
from data.pipelines.rfp_response.generators.plumbing import ChatFn, DepartmentContext, GeneratedDraft
from data.pipelines.rfp_response.handoff import ticket_part1_text

_GENERATORS: dict[str, Callable[..., GeneratedDraft]] = {
    "marketing": marketing.generate,
    "operaciones": operaciones.generate,
    "procurement": procurement.generate,
    "training": training.generate,
}


@dataclass
class DraftOutcome:
    department_id: str
    ok: bool
    error: str | None = None
    figure_findings: list[FigureFinding] = field(default_factory=list)


def _payload_department(payload: dict[str, Any], department_id: str) -> dict[str, Any]:
    for row in payload.get("by_department") or []:
        if isinstance(row, dict) and row.get("department") == department_id:
            return row
    return {}


def _context_for(
    department_id: str,
    *,
    meta: RfpMetadata | None,
    section: DepartmentSection,
    payload: dict[str, Any],
    ticket_handoff: str = "",
) -> DepartmentContext:
    row = _payload_department(payload, department_id)
    return DepartmentContext(
        department_id=department_id,
        client_name=None if meta is None else meta.client_name,
        location=None if meta is None else meta.location,
        service_type=None if meta is None else meta.service_type,
        scope=None if meta is None else meta.scope,
        deadline=None if meta is None else meta.deadline,
        budget_range=None if meta is None else meta.budget_range,
        needs=[str(item) for item in (row.get("needs") or [])],
        open_questions=[str(item) for item in (section.open_questions or [])],
        contact=str(row.get("contact") or section.suggested_contact_role or suggested_contact_for(department_id)),
        key_aspects=[str(item) for item in (section.key_aspects or [])],
        prompt_context=section.prompt_context or "",
        contradictions=[
            item for item in (payload.get("contradictions") or []) if isinstance(item, dict)
        ],
        low_classifier_confidence=bool(payload.get("low_classifier_confidence")),
        classifier_confidence=payload.get("classifier_confidence"),
        ticket_handoff=ticket_handoff,
    )


def _persist(ticket_id: UUID, draft: GeneratedDraft) -> None:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == draft.department_id,
            )
        ).one()
        row.draft_content = draft.markdown
        row.open_questions = list(draft.open_questions)
        db.add(row)
        db.commit()


def _record_failure(ticket_id: UUID, department_id: str, message: str) -> None:
    note = f"Generator failed: {message}"
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        questions = [str(item) for item in (row.open_questions or [])]
        if note not in questions:
            questions.append(note)
        row.open_questions = questions
        db.add(row)
        db.commit()


def draft_ticket(
    ticket_id: UUID,
    *,
    chat: ChatFn | None = None,
    feedback_by_department: dict[str, str] | None = None,
) -> list[DraftOutcome]:
    """Claim the ticket, then draft only the departments Part 1 marked as needed.

    Each department uses its own database session. One failure does not roll
    back another department's draft. The ticket stays ``drafting``.
    """
    claim_for_drafting(ticket_id)
    feedback_by_department = feedback_by_department or {}
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        payload = dict(ticket.synthesizer_payload or {})
        needed = list((meta.departments_needed if meta is not None else None) or payload.get("departments_needed") or [])
        section_by_id = {row.department_id: row for row in sections}
        ticket_handoff = ticket_part1_text(meta=meta, sections=sections, payload=payload)
        contexts: dict[str, DepartmentContext] = {}
        for department_id in needed:
            section = section_by_id.get(department_id)
            if section is None:
                continue
            contexts[department_id] = _context_for(
                department_id,
                meta=meta,
                section=section,
                payload=payload,
                ticket_handoff=ticket_handoff,
            )
        missing = [department_id for department_id in needed if department_id not in contexts]

    outcomes: list[DraftOutcome] = []

    def _one(department_id: str) -> DraftOutcome:
        generate = _GENERATORS[department_id]
        try:
            draft = generate(
                contexts[department_id],
                feedback_for_generator=feedback_by_department.get(department_id),
                chat=chat,
            )
            _persist(ticket_id, draft)
        except Exception as exc:  # noqa: BLE001 — isolate this department
            message = f"{type(exc).__name__}: {exc}"
            _record_failure(ticket_id, department_id, message)
            return DraftOutcome(department_id=department_id, ok=False, error=message)
        return DraftOutcome(
            department_id=department_id,
            ok=True,
            figure_findings=list(draft.figure_findings),
        )

    workers = [
        department_id
        for department_id in needed
        if department_id in _GENERATORS and department_id in contexts
    ]
    unknown = [
        department_id
        for department_id in needed
        if department_id in contexts and department_id not in _GENERATORS
    ]
    if workers:
        with ThreadPoolExecutor(max_workers=len(workers)) as pool:
            futures = {pool.submit(_one, department_id): department_id for department_id in workers}
            for future in as_completed(futures):
                outcomes.append(future.result())
    for department_id in unknown:
        message = f"LookupError: no generator for {department_id}"
        _record_failure(ticket_id, department_id, message)
        outcomes.append(
            DraftOutcome(
                department_id=department_id,
                ok=False,
                error=f"Generator failed: {message}",
            )
        )
    for department_id in missing:
        message = "Generator failed: LookupError: no department section row"
        outcomes.append(DraftOutcome(department_id=department_id, ok=False, error=message))
    order = {department_id: index for index, department_id in enumerate(needed)}
    outcomes.sort(key=lambda item: order.get(item.department_id, 99))
    return outcomes
