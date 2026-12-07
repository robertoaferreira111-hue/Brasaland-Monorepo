"""Shared LLM call and draft guards for the four department generators.

The Part 1 rule registry does not scope any rule to one department, so every
generator receives the full checklist. Department modules only add the
BRIEFING §2.1 focus for that department.

Figures that are not in the Part 1 handoff are replaced with "to be confirmed".
The only extra number allowed is a conversion of an RFP money amount through
``RFP_FX_COP_PER_USD``, and that conversion is labeled as a reference rate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

from data.pipelines.rfp_intake.constants import DEPARTMENTS
from data.pipelines.rfp_intake.llm import chat_json
from data.pipelines.rfp_response.config import reference_fx_cop_per_usd
from data.pipelines.rfp_response.rules import GUIDELINE_RULES

ChatFn = Callable[..., dict[str, Any]]

_PILLARS = ("consistent quality", "warm experience", "speed of service")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_MONEY = re.compile(
    r"(?P<prefix>USD|COP|US\$|\$)\s*(?P<left>\d[\d,]*(?:\.\d+)?)"
    r"|(?P<right>\d[\d,]*(?:\.\d+)?)\s*(?P<suffix>USD|COP)",
    re.IGNORECASE,
)
_SETUP_PHRASE = "at least 10 business days"
_VALIDITY_PHRASE = "30 days from issuance"


@dataclass
class DepartmentContext:
    """Part 1 handoff for one department. No PDF path and no full-document markdown."""

    department_id: str
    client_name: str | None = None
    location: str | None = None
    service_type: str | None = None
    scope: str | None = None
    deadline: str | None = None
    budget_range: str | None = None
    needs: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    contact: str = ""
    key_aspects: list[str] = field(default_factory=list)
    prompt_context: str = ""
    contradictions: list[dict[str, Any]] = field(default_factory=list)
    low_classifier_confidence: bool = False
    classifier_confidence: float | None = None


@dataclass
class GeneratedDraft:
    department_id: str
    markdown: str
    open_questions: list[str]


def _source_text(context: DepartmentContext) -> str:
    parts = [
        context.client_name or "",
        context.location or "",
        context.service_type or "",
        context.scope or "",
        context.deadline or "",
        context.budget_range or "",
        context.contact,
        context.prompt_context,
        "\n".join(context.needs),
        "\n".join(context.open_questions),
        "\n".join(context.key_aspects),
    ]
    return "\n".join(parts)


def _norm_number(raw: str) -> str:
    return raw.replace(",", "")


def _number_set(text: str) -> set[str]:
    return {_norm_number(match.group(0)) for match in _NUMBER.finditer(text or "")}


def _money_by_code(text: str) -> dict[str, set[str]]:
    found = {"USD": set(), "COP": set()}
    for match in _MONEY.finditer(text or ""):
        prefix = (match.group("prefix") or "").upper()
        suffix = (match.group("suffix") or "").upper()
        raw = match.group("left") or match.group("right")
        if not raw:
            continue
        if prefix in {"USD", "US$", "$"} or suffix == "USD":
            found["USD"].add(_norm_number(raw))
        elif prefix == "COP" or suffix == "COP":
            found["COP"].add(_norm_number(raw))
    return found


def _format_amount(value: float) -> str:
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text


def _fx_allowed(source_money: dict[str, set[str]], rate: float) -> set[str]:
    allowed: set[str] = set()
    for raw in source_money["USD"]:
        allowed.add(_format_amount(float(raw) * rate))
    for raw in source_money["COP"]:
        allowed.add(_format_amount(float(raw) / rate))
    return allowed


def _protect_rule_phrases(markdown: str) -> tuple[str, list[tuple[str, str]]]:
    protected: list[tuple[str, str]] = []
    text = markdown
    for phrase, token in (
        (_SETUP_PHRASE, "__RULE_SETUP__"),
        (_VALIDITY_PHRASE, "__RULE_VALIDITY__"),
        ("10 business days", "__RULE_SETUP_BARE__"),
        ("30 days", "__RULE_VALIDITY_BARE__"),
    ):
        if phrase in text:
            protected.append((token, phrase))
            text = text.replace(phrase, token)
    return text, protected


def _restore(text: str, protected: list[tuple[str, str]]) -> str:
    for token, phrase in protected:
        text = text.replace(token, phrase)
    return text


def guard_unknown_figures(
    markdown: str,
    source_text: str,
    *,
    fx_rate: float | None,
) -> tuple[str, list[str]]:
    """Replace numbers that are not in the handoff and not a labeled FX conversion."""
    allowed = _number_set(source_text)
    if fx_rate is not None:
        allowed |= _fx_allowed(_money_by_code(source_text), fx_rate)
    shielded, protected = _protect_rule_phrases(markdown)
    questions: list[str] = []

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        if _norm_number(raw) in allowed:
            return raw
        questions.append(
            f"Figure {raw} is not in the Part 1 handoff and is to be confirmed."
        )
        return "to be confirmed"

    cleaned = _NUMBER.sub(replace, shielded)
    return _restore(cleaned, protected), questions


def _currency_gaps(
    markdown: str,
    source_text: str,
    *,
    fx_rate: float | None,
) -> tuple[str, list[str]]:
    """Fill the other currency only from a money amount that survived the figure guard.

    A leftover currency word with no handoff amount is already an open question
    from ``guard_unknown_figures``. This step does not claim the RFP stated it.
    """
    draft_money = _money_by_code(markdown)
    source_money = _money_by_code(source_text)
    has_usd = bool(draft_money["USD"])
    has_cop = bool(draft_money["COP"])
    if has_usd == has_cop:
        return markdown, []
    present = "USD" if has_usd else "COP"
    missing = "COP" if has_usd else "USD"
    stated = draft_money[present] & source_money[present]
    if not stated:
        return markdown, []
    questions: list[str] = []
    lines: list[str] = []
    if fx_rate is not None:
        for raw in sorted(stated, key=lambda item: float(item)):
            amount = float(raw)
            if present == "USD":
                converted = _format_amount(amount * fx_rate)
                lines.append(
                    f"COP {converted} is a reference conversion of USD {raw} "
                    f"at RFP_FX_COP_PER_USD={fx_rate:g} (not an RFP figure)."
                )
            else:
                converted = _format_amount(amount / fx_rate)
                lines.append(
                    f"USD {converted} is a reference conversion of COP {raw} "
                    f"at RFP_FX_COP_PER_USD={fx_rate:g} (not an RFP figure)."
                )
    else:
        lines.append(f"The {missing} amount is to be confirmed.")
        questions.append(
            f"The handoff states a price in {present} only, and "
            f"RFP_FX_COP_PER_USD is not set, so the {missing} amount is to be confirmed."
        )
    return markdown.rstrip() + "\n\n" + "\n".join(lines) + "\n", questions


def _ensure_registry_phrases(markdown: str) -> str:
    text = markdown.rstrip()
    lower = text.casefold()
    if any(pillar not in lower for pillar in _PILLARS):
        text += (
            "\n\nBrasaland's brand pillars are consistent quality, "
            "warm experience, and speed of service."
        )
    if "30 days" not in text.casefold():
        text += "\n\nThis offer is valid for 30 days from issuance."
    if "10 business days" not in text.casefold():
        text += "\n\nSetup and delivery will take at least 10 business days."
    return text + "\n"


def _surface_flags(markdown: str, context: DepartmentContext) -> str:
    if not context.low_classifier_confidence and not context.contradictions:
        return markdown
    lines = ["", "## Part 1 flags", ""]
    if context.low_classifier_confidence:
        confidence = (
            "unspecified"
            if context.classifier_confidence is None
            else str(context.classifier_confidence)
        )
        lines.append(
            f"- low_classifier_confidence is true (classifier confidence {confidence}). "
            "This draft does not treat the classification as settled."
        )
    for item in context.contradictions:
        lines.append(
            "- Contradiction surfaced, not resolved: "
            + ", ".join(f"{key}={value}" for key, value in item.items())
        )
    return markdown.rstrip() + "\n" + "\n".join(lines) + "\n"


def rule_checklist() -> str:
    """Full registry. No rule carries a department scope."""
    lines = []
    for rule in GUIDELINE_RULES:
        lines.append(f"- {rule.rule_id} ({rule.judgment}): {rule.description}")
    return "\n".join(lines)


def render_user(
    context: DepartmentContext,
    feedback_for_generator: str | None,
) -> str:
    fx = reference_fx_cop_per_usd()
    fx_line = (
        "RFP_FX_COP_PER_USD is not set. Do not convert currencies."
        if fx is None
        else (
            f"RFP_FX_COP_PER_USD={fx:g} may convert a money figure that is already "
            "in the handoff. Label that result as a reference exchange rate, not an RFP figure."
        )
    )
    feedback = (feedback_for_generator or "").strip()
    feedback_block = (
        f"\n# Evaluator feedback\n{feedback}\n" if feedback else "\n# Evaluator feedback\n(none)\n"
    )
    return (
        f"# Department\n{context.department_id}\n"
        f"# Contact\n{context.contact}\n"
        f"# Shared metadata\n"
        f"client_name={context.client_name}\n"
        f"location={context.location}\n"
        f"service_type={context.service_type}\n"
        f"scope={context.scope}\n"
        f"deadline={context.deadline}\n"
        f"budget_range={context.budget_range}\n"
        f"# Needs\n{list(context.needs)}\n"
        f"# Key aspects\n{list(context.key_aspects)}\n"
        f"# Open questions already recorded\n{list(context.open_questions)}\n"
        f"# Department extract\n{context.prompt_context}\n"
        f"# Contradictions\n{list(context.contradictions)}\n"
        f"# low_classifier_confidence\n{context.low_classifier_confidence}\n"
        f"# Exchange rate\n{fx_line}\n"
        f"{feedback_block}"
    )


def system_prompt(department_id: str, focus: str) -> str:
    dept = DEPARTMENTS[department_id]
    return (
        f"You write the {department_id} section of a Brasaland proposal "
        f"for {dept.name} ({dept.owner}). "
        f"Write only this department's contribution: {focus} "
        "Reply with one JSON object: "
        '{"draft_markdown":"...","open_questions":["..."]}. '
        "Use only facts in the user message. Never invent a price, volume, date, "
        "or headcount. If a needed figure is absent, write \"to be confirmed\" and "
        "add an open question. Do not resolve contradictions. "
        "Use the brand pillar phrases exactly: consistent quality, warm experience, "
        "speed of service. Do not promise setup or delivery in fewer than 10 business days. "
        "Do not name competitors. State that the offer is valid for 30 days from issuance. "
        "When a price appears, express it in both COP and USD.\n"
        f"Rules:\n{rule_checklist()}\n"
    )


def complete_draft(
    context: DepartmentContext,
    *,
    department_id: str,
    focus: str,
    feedback_for_generator: str | None = None,
    chat: ChatFn | None = None,
) -> GeneratedDraft:
    """Call the model once, then apply figure and registry guards. No second call."""
    if context.department_id != department_id:
        raise ValueError(
            f"{department_id} generator received department_id {context.department_id!r}"
        )
    call = chat or chat_json
    raw = call(
        system=system_prompt(department_id, focus),
        user=render_user(context, feedback_for_generator),
    )
    if not isinstance(raw, dict) or not isinstance(raw.get("draft_markdown"), str):
        raise ValueError(f"{department_id} generator returned malformed JSON")
    model_questions = [
        str(item).strip()
        for item in (raw.get("open_questions") or [])
        if str(item).strip()
    ]
    source = _source_text(context)
    fx_rate = reference_fx_cop_per_usd()
    markdown, figure_questions = guard_unknown_figures(
        raw["draft_markdown"],
        source,
        fx_rate=fx_rate,
    )
    markdown, currency_questions = _currency_gaps(markdown, source, fx_rate=fx_rate)
    markdown = _ensure_registry_phrases(markdown)
    markdown = _surface_flags(markdown, context)
    open_questions = list(context.open_questions)
    for question in [*model_questions, *figure_questions, *currency_questions]:
        if question not in open_questions:
            open_questions.append(question)
    return GeneratedDraft(
        department_id=department_id,
        markdown=markdown,
        open_questions=open_questions,
    )
