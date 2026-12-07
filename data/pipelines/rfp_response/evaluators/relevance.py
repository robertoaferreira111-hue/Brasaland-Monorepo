"""Relevance of one department draft against the Part 1 handoff.

Judges ``key_aspects`` and open questions from that department's handoff.
An aspect the draft explicitly marks as to-be-confirmed counts as addressed.
Only a missing or ignored aspect fails through ``missing_aspects``.

``unsupported_claims`` lists factual statements about the client, the
properties, the scope, or the schedule that the handoff does not support.
Any such claim fails relevance. Copied client submission instructions that
are not proposal content go in ``findings`` and do not fail by themselves.

The README fields stay. ``unsupported_claims`` and ``findings`` are additive.
"""

from __future__ import annotations

from typing import Any, Callable

from data.pipelines.rfp_intake.llm import chat_json
from data.pipelines.rfp_response.models import RelevanceResult

ChatFn = Callable[..., dict[str, Any]]

_SYSTEM = (
    "You check one Brasaland proposal section against that department's "
    "Part 1 handoff (key aspects and open questions). Reply with one JSON "
    "object: "
    '{"missing_aspects":["..."],"unsupported_claims":["..."],"findings":["..."]}. '
    "missing_aspects are specific, nameable handoff asks the draft ignores. "
    "An aspect the draft explicitly marks as to-be-confirmed is addressed "
    "and must not appear in missing_aspects. "
    "unsupported_claims are factual statements about the client, the "
    "properties, the scope, or the schedule that the handoff does not "
    "support. A commitment about those topics that the handoff does not "
    "support is an unsupported claim. "
    "Do not list required company compliance language as unsupported: "
    "the three brand pillars (consistent quality, warm experience, speed "
    "of service), a 30-day offer validity, prices in both COP and USD, or "
    "a floor of at least 10 business days for setup or delivery. "
    "findings note copied client submission instructions that are not "
    "proposal content; those alone are not failures. "
    "Do not invent aspects or claims."
)


def evaluate_relevance(
    draft: str,
    handoff: str,
    *,
    chat: ChatFn | None = None,
) -> RelevanceResult:
    """Ask the model for gaps, grounding, and non-failing findings."""
    call = chat or chat_json
    raw = call(
        system=_SYSTEM,
        user=f"# Handoff\n{handoff}\n\n# Draft\n{draft}\n",
    )
    if not isinstance(raw, dict):
        raise ValueError("relevance evaluator returned malformed JSON")
    missing = _strings(raw.get("missing_aspects"))
    unsupported = _strings(raw.get("unsupported_claims"))
    findings = _strings(raw.get("findings"))
    return RelevanceResult(
        passed=not missing and not unsupported,
        missing_aspects=missing,
        unsupported_claims=unsupported,
        findings=findings,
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
