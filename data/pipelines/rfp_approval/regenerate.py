"""Regenerate one department section after a human change request.

Calls the Part 2 generator and ``evaluate_section`` for that department only.
Does not call the Part 2 loop, does not change ticket status, and does not
reset ``approval_status``. ``loop._persist_section`` always writes
``approval_status='pending'``, so this adapter writes the new draft and
evaluation itself.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_approval.facts import refresh_section_facts
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
from data.pipelines.rfp_response.config import reference_fx_cop_per_usd
from data.pipelines.rfp_response.evaluators import evaluate_section
from data.pipelines.rfp_response.generators.plumbing import ChatFn, handoff_text
from data.pipelines.rfp_response.handoff import ticket_part1_text
from data.pipelines.rfp_response.orchestrator import _GENERATORS, _context_for


def regenerate_department(
    ticket_id: UUID,
    department_id: str,
    *,
    comment: str,
    previous_draft: str,
    chat: ChatFn | None = None,
) -> tuple[str, dict[str, Any]]:
    """Run the Part 2 generator and evaluators once, then store the new draft.

    ``comment`` is the human change request. It is passed as
    ``feedback_for_generator``. ``previous_draft`` is the draft the owner
    reviewed. Returns the new markdown and the stored evaluation dict.
    """
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        section = next(
            (row for row in sections if row.department_id == department_id),
            None,
        )
        if section is None:
            raise ValueError(f"no {department_id} section for ticket {ticket_id}")
        payload = dict(ticket.synthesizer_payload or {})
        context = _context_for(
            department_id,
            meta=meta,
            section=section,
            payload=payload,
            ticket_handoff=ticket_part1_text(
                meta=meta, sections=sections, payload=payload
            ),
        )

    generator = _GENERATORS[department_id]
    draft = generator(
        context,
        feedback_for_generator=comment,
        previous_draft=previous_draft,
        chat=chat,
    )
    evaluation = evaluate_section(
        department_id,
        draft.markdown,
        handoff_text(context),
        key_aspects=list(context.key_aspects),
        open_questions=list(draft.open_questions),
        ticket_handoff=context.ticket_handoff or None,
        client_name=context.client_name,
        model_open_questions=[],
        fx_rate=reference_fx_cop_per_usd(),
        chat=chat,
    )
    column = evaluation.to_column()
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        row.draft_content = draft.markdown
        row.open_questions = list(draft.open_questions)
        row.evaluation_results = column
        db.add(row)
        db.commit()
    refresh_section_facts(ticket_id, department_id)
    return draft.markdown, column
