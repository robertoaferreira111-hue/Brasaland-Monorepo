"""Detect figures in a draft that have no source. Does not edit the draft.

A figure is sourced when its value appears anywhere in the ticket's Part 1
handoff (synthesizer payload, metadata, and every department extract), equals
the configured reference rate, is a handoff money amount converted at that rate
and the surrounding text labels it as a reference conversion, or is the 30-day
validity or the 10-business-day floor from BRIEFING §5. Dates and counts that
appear in the handoff match by numeric value, so ``60,000`` and ``60000`` are
the same figure. The BRIEFING bans numbers absent from the document, not
numbers absent from one department's extract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_MONEY = re.compile(
    r"(?:USD|COP|US\$|\$)\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"|(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?:USD|COP)",
    re.IGNORECASE,
)
_RULE_30 = re.compile(r"\b30(?:\s*-\s*|\s+)days?\b", re.IGNORECASE)
_RULE_10 = re.compile(r"\b10\s+business\s+days\b", re.IGNORECASE)
_REFERENCE_LABEL = re.compile(
    r"reference (?:exchange )?rate|reference conversion|not an rfp figure",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class FigureFinding:
    """One number that this check cannot source.

    ``where`` is ``draft`` or ``open_question``. Open-question findings cover
    only questions the model wrote, not questions Part 1 already stored.
    """

    figure: str
    reason: str
    where: str = "draft"


def _parse(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None


def _values(text: str) -> set[Decimal]:
    found: set[Decimal] = set()
    for match in _NUMBER.finditer(text or ""):
        value = _parse(match.group(0))
        if value is not None:
            found.add(value)
    return found


def _money_values(text: str) -> set[Decimal]:
    found: set[Decimal] = set()
    for match in _MONEY.finditer(text or ""):
        raw = match.group(1) or match.group(2)
        value = _parse(raw or "")
        if value is not None:
            found.add(value)
    return found


def _conversions(handoff: str, fx_rate: Decimal) -> set[Decimal]:
    converted: set[Decimal] = set()
    for amount in _money_values(handoff):
        converted.add(amount * fx_rate)
        if fx_rate != 0:
            converted.add(amount / fx_rate)
    return converted


def _rule_spans(draft: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern in (_RULE_30, _RULE_10):
        spans.extend((match.start(), match.end()) for match in pattern.finditer(draft))
    return spans


def _inside(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(span_start <= start and end <= span_end for span_start, span_end in spans)


def _sentence(draft: str, start: int, end: int) -> str:
    left = max(draft.rfind(".", 0, start), draft.rfind("\n", 0, start))
    right_dot = draft.find(".", end)
    right_nl = draft.find("\n", end)
    candidates = [index for index in (right_dot, right_nl) if index != -1]
    right = min(candidates) if candidates else len(draft)
    return draft[left + 1 : right]


def _findings_in(
    text: str,
    *,
    where: str,
    handoff_values: set[Decimal],
    rate: Decimal | None,
    converted: set[Decimal],
) -> list[FigureFinding]:
    findings: list[FigureFinding] = []
    rule_spans = _rule_spans(text or "")
    for match in _NUMBER.finditer(text or ""):
        raw = match.group(0)
        value = _parse(raw)
        if value is None or _inside(match.start(), match.end(), rule_spans):
            continue
        if value in handoff_values or (rate is not None and value == rate):
            continue
        window = _sentence(text, match.start(), match.end())
        if value in converted and _REFERENCE_LABEL.search(window):
            continue
        reason = (
            "no source in the Part 1 handoff, the configured reference "
            "rate, a labeled conversion, or a briefing rule quantity"
        )
        if where == "open_question":
            reason = "In a model open question: " + reason
        findings.append(FigureFinding(figure=raw, reason=reason, where=where))
    return findings


def detect_unsourced_figures(
    draft: str,
    handoff: str,
    fx_rate: float | None = None,
    model_open_questions: list[str] | None = None,
) -> list[FigureFinding]:
    """Return findings for unsourced numbers in the draft and model questions.

    ``draft``, ``handoff``, and ``model_open_questions`` are read only. Pass
    only questions the model wrote. Part 1 questions stay out of this list.
    """
    rate = None if fx_rate is None else Decimal(str(fx_rate))
    handoff_values = _values(handoff)
    converted = set() if rate is None else _conversions(handoff, rate)
    findings = _findings_in(
        draft,
        where="draft",
        handoff_values=handoff_values,
        rate=rate,
        converted=converted,
    )
    for question in model_open_questions or []:
        findings.extend(
            _findings_in(
                question,
                where="open_question",
                handoff_values=handoff_values,
                rate=rate,
                converted=converted,
            )
        )
    return findings
