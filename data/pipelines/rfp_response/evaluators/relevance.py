"""Relevance of one department draft against the Part 1 handoff.

``missing_aspects`` records RFP asks the draft does not cover. A cautious or
incomplete draft still passes. ``unsupported_claims`` records factual
statements about the client, the properties, the scope, or the schedule that
the handoff does not support. Any such claim fails relevance.

The README fields stay. ``unsupported_claims`` is additive.
"""

from __future__ import annotations

from typing import Any, Callable

from data.pipelines.rfp_intake.llm import chat_json
from data.pipelines.rfp_response.models import RelevanceResult

ChatFn = Callable[..., dict[str, Any]]

_SYSTEM = (
    "You check one Brasaland proposal section against a Part 1 handoff. "
    "Reply with one JSON object: "
    '{"missing_aspects":["..."],"unsupported_claims":["..."]}. '
    "missing_aspects are handoff asks this section does not address. "
    "unsupported_claims are statements about the client, the properties, "
    "the scope, or the schedule that the handoff does not support. "
    "A commitment the handoff does not support is an unsupported claim. "
    "Do not treat a gap, a question, or the words 'to be confirmed' as an "
    "unsupported claim. Do not invent claims."
)


def evaluate_relevance(
    draft: str,
    handoff: str,
    *,
    chat: ChatFn | None = None,
) -> RelevanceResult:
    """Ask the model for gaps and unsupported claims. Pass/fail is derived here."""
    call = chat or chat_json
    raw = call(
        system=_SYSTEM,
        user=f"# Handoff\n{handoff}\n\n# Draft\n{draft}\n",
    )
    if not isinstance(raw, dict):
        raise ValueError("relevance evaluator returned malformed JSON")
    missing = _strings(raw.get("missing_aspects"))
    unsupported = _strings(raw.get("unsupported_claims"))
    return RelevanceResult(
        passed=not unsupported,
        missing_aspects=missing,
        unsupported_claims=unsupported,
    )


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    found: list[str] = []
    for item in value:
        text = str(item).strip()
        if text and text not in found:
            found.append(text)
    return found
