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
    prompt = (
        f"{question}\n\nAnswer in one or two sentences, then redirect to Brasaland location operations."
    )
    try:
        from services.agent.chat_stream import (
            chat_stream_enabled,
            current_stream_handle,
            emit_delta,
        )

        if chat_stream_enabled():
            parts: list[str] = []
            for delta in rag.stream_turn(
                prompt, system=MANAGER_SYSTEM, handle=current_stream_handle()
            ):
                parts.append(delta)
                emit_delta(delta)
            raw = "".join(parts).strip()
            if not raw:
                raise rag.AnswerError("Generation model returned an empty answer")
        else:
            raw = rag.complete_turn(prompt, system=MANAGER_SYSTEM)
    except rag.GenerationCancelled:
        raise
    except Exception:
        raw = _offline_brief(question)
    text = ensure_redirect(raw)
    reviewed = review_output(text)
    return reviewed.text, reviewed.replaced, reviewed.failure_type, reviewed.guardrail
