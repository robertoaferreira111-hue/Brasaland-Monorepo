"""Training generator. New recipe or standard development, and certification time."""

from __future__ import annotations

from data.pipelines.rfp_response.generators.plumbing import (
    ChatFn,
    DepartmentContext,
    GeneratedDraft,
    complete_draft,
)

DEPARTMENT_ID = "training"
_FOCUS = (
    "If the request needs a new recipe or standard, the development time "
    "and the certification time. Jake Morrison owns this section. "
    "If the handoff does not require a new recipe, say that training is not required."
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
