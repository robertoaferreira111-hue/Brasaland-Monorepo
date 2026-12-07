"""Marketing generator. Brand terms, exclusivity, co-branding, and offer validity."""

from __future__ import annotations

from data.pipelines.rfp_response.generators.plumbing import (
    ChatFn,
    DepartmentContext,
    GeneratedDraft,
    complete_draft,
)

DEPARTMENT_ID = "marketing"
_FOCUS = (
    "Brand terms, exclusivity, co-branding, and the offer validity period. "
    "Camila Ospina owns the ticket."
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
