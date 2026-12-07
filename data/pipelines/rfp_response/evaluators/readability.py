"""Readability pass/fail for a Part 2 draft.

Plain text treatment, used only by this evaluator:

- Markdown emphasis markers (``*``, ``_``, backticks) are removed.
- A heading or a list item that has no terminal punctuation is given a period,
  so it counts as its own sentence. Punctuation-free bullets are not joined
  into one long sentence, which would inflate Flesch-Kincaid and Gunning fog.

Part 1 still uses its own preparer in ``compute_readability_scores``. Thresholds
default to Flesch-Kincaid 14 and Gunning fog 17 (environment-overridable),
because real drafts of this kind score about 10–13 FK and 12–16 fog. A text
under 100 words is non-failing.
"""

from __future__ import annotations

import re

from data.pipelines.rfp_intake.metrics import compute_readability_scores
from data.pipelines.rfp_response.config import interpret_readability
from data.pipelines.rfp_response.models import ReadabilityResult

_EMPHASIS = re.compile(r"[*_`]+")
_HEADING = re.compile(r"^#{1,6}\s+")
_BULLET = re.compile(r"^(?:[-*+]|\d+\.)\s+")


def plain_proposal_text(markdown: str) -> str:
    """Turn a proposal section into sentences for the readability formulas."""
    sentences: list[str] = []
    for line in (markdown or "").splitlines():
        stripped = _EMPHASIS.sub("", line.strip())
        stripped = _HEADING.sub("", stripped)
        stripped = _BULLET.sub("", stripped)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if not stripped:
            continue
        if stripped[-1] not in ".!?":
            stripped += "."
        sentences.append(stripped)
    return " ".join(sentences)


def evaluate_readability(draft: str) -> ReadabilityResult:
    """Score ``draft`` on the plain-text treatment above."""
    return interpret_readability(
        compute_readability_scores(draft, plain_text=plain_proposal_text)
    )
