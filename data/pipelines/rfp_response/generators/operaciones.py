"""Operations generator. Feasibility, capacity, setup time, and cost per event."""

from __future__ import annotations

from data.pipelines.rfp_response.generators.plumbing import (
    ChatFn,
    DepartmentContext,
    GeneratedDraft,
    complete_draft,
)

DEPARTMENT_ID = "operaciones"
_FOCUS = (
    "Operational feasibility: kitchen and staff capacity, setup times, "
    "and cost per event. Felipe Guerrero owns this section."
)


def generate(
    context: DepartmentContext,
    *,
    feedback_for_generator: str | None = None,
    previous_draft: str | None = None,
    chat: ChatFn | None = None,
) -> GeneratedDraft:
    return complete_draft(
        context,
        department_id=DEPARTMENT_ID,
        focus=_FOCUS,
        feedback_for_generator=feedback_for_generator,
        previous_draft=previous_draft,
        chat=chat,
    )
