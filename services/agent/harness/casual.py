"""Brief out-of-domain answers. Tools and manuals are not consulted."""

from __future__ import annotations

import data.pipelines.rag as rag

from services.agent.harness.output_guards import review_output
from services.agent.harness.responses import REDIRECT
from services.agent.harness.system_prompt import MANAGER_SYSTEM


def _offline_brief(question: str) -> str:
    del question
    return "Hello."


def ensure_redirect(text: str) -> str:
    body = text.strip()
    if not body:
        body = "Hello."
    if "brasaland" in body.casefold():
        return body
    return f"{body}\n\n{REDIRECT}"


def answer_casual(question: str) -> tuple[str, bool, str | None, str | None]:
    """Return text, whether output review replaced it, failure type, and guardrail.

    A generation failure still redirects. It does not raise to the graph.
    """
    try:
        raw = rag.complete_turn(
            f"{question}\n\nAnswer in one or two sentences, then redirect to Brasaland location operations.",
            system=MANAGER_SYSTEM,
        )
    except Exception:
        raw = _offline_brief(question)
    text = ensure_redirect(raw)
    reviewed = review_output(text)
    return reviewed.text, reviewed.replaced, reviewed.failure_type, reviewed.guardrail
