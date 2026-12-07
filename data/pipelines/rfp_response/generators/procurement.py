"""Procurement generator. Ingredient cost from stated volume, and supplier lead times."""

from __future__ import annotations

from data.pipelines.rfp_response.generators.plumbing import (
    ChatFn,
    DepartmentContext,
    GeneratedDraft,
    complete_draft,
)

DEPARTMENT_ID = "procurement"
_FOCUS = (
    "Estimated ingredient cost based on the stated volume, and supplier lead times. "
    "Lucía Fernández owns this section."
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
