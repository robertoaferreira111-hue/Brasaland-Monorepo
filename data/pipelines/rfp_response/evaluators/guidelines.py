"""BRIEFING guideline checks. They do not rewrite the draft.

Pillar phrases are matched after case folding and after ``*``, ``_``, and
backtick emphasis is removed. When the exact phrases are absent, an optional
model call may accept a clear paraphrase.

Setup day counts below 10 are closed. Open phrases such as ``within a week``
or ``48 hours`` use a model. Competitor names use a model, with an optional
configured list that is empty by default. Brasaland and the client are never
competitors.

Unsourced figures use the Phase 2c detector as ``GUIDELINE_UNSOURCED_FIGURES``
(BRIEFING §2.3). Only the draft and model-written open questions are scanned.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from data.pipelines.rfp_intake.llm import chat_json
from data.pipelines.rfp_response.config import competitor_names, reference_fx_cop_per_usd
from data.pipelines.rfp_response.figures import detect_unsourced_figures
from data.pipelines.rfp_response.models import ComplianceResult
from data.pipelines.rfp_response.rules import RULES_BY_ID

ChatFn = Callable[..., dict[str, Any]]

_EMPHASIS = re.compile(r"[*_`]+")
_PILLARS = ("consistent quality", "warm experience", "speed of service")
_VALIDITY = re.compile(r"\b30(?:\s*-\s*|\s+)days?\b", re.IGNORECASE)
_USD_AMOUNT = re.compile(
    r"(?:USD|US\$|\$)\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s*USD",
    re.IGNORECASE,
)
_COP_AMOUNT = re.compile(
    r"COP\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s*COP",
    re.IGNORECASE,
)
_COP_TBC = re.compile(
    r"COP[^.\n]{0,60}to be confirmed|to be confirmed[^.\n]{0,60}COP",
    re.IGNORECASE,
)
_USD_TBC = re.compile(
    r"(?:USD|US\$|\$)[^.\n]{0,60}to be confirmed|to be confirmed[^.\n]{0,60}(?:USD|US\$)",
    re.IGNORECASE,
)
_BUSINESS_DAYS = re.compile(r"\b(\d+)\s+business\s+days\b", re.IGNORECASE)


def normalize_emphasis(text: str) -> str:
    """Case-folded text with markdown emphasis markers removed."""
    return _EMPHASIS.sub("", text or "").casefold()


def pillars_present(text: str) -> bool:
    """True when all three pillar phrases are present, ignoring emphasis."""
    normalized = normalize_emphasis(text)
    return all(pillar in normalized for pillar in _PILLARS)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", text or "") if part.strip()]


def _numeric_under_ten(text: str) -> list[str]:
    hits: list[str] = []
    for sentence in _sentences(text):
        lowered = sentence.casefold()
        if "setup" not in lowered and "delivery" not in lowered:
            continue
        for match in _BUSINESS_DAYS.finditer(sentence):
            if int(match.group(1)) < 10:
                hits.append(sentence)
    return hits


def _price_violation(draft: str) -> str | None:
    has_usd = bool(_USD_AMOUNT.search(draft or ""))
    has_cop = bool(_COP_AMOUNT.search(draft or ""))
    if has_usd == has_cop:
        return None
    if has_usd and not has_cop and _COP_TBC.search(draft or ""):
        return None
    if has_cop and not has_usd and _USD_TBC.search(draft or ""):
        return None
    missing = "COP" if has_usd else "USD"
    present = "USD" if has_usd else "COP"
    return (
        f"Price appears in {present} without a {missing} counterpart amount "
        f"or an explicit {missing} to-be-confirmed statement."
    )


def _llm_bool(chat: ChatFn, *, system: str, user: str, key: str) -> bool:
    raw = chat(system=system, user=user)
    if not isinstance(raw, dict):
        raise ValueError("guideline LLM returned malformed JSON")
    return bool(raw.get(key))


def evaluate_guidelines(
    draft: str,
    *,
    handoff: str = "",
    client_name: str | None = None,
    model_open_questions: list[str] | None = None,
    fx_rate: float | None = None,
    chat: ChatFn | None = None,
) -> ComplianceResult:
    """Apply the registry. Does not edit ``draft``."""
    call = chat or chat_json
    rule_ids: list[str] = []
    violations: list[str] = []

    price = _price_violation(draft)
    if price:
        rule_ids.append("GUIDELINE_PRICE_BOTH_CURRENCIES")
        violations.append(price)

    if not pillars_present(draft):
        conveyed = _llm_bool(
            call,
            system=(
                "Decide whether a Brasaland proposal section conveys the three "
                "brand pillars: consistent quality, warm experience, and speed "
                "of service. Exact wording is not required. Reply with one JSON "
                'object: {"pillars_conveyed": true|false}.'
            ),
            user=draft,
            key="pillars_conveyed",
        )
        if not conveyed:
            rule_ids.append("GUIDELINE_BRAND_PILLARS")
            violations.append(RULES_BY_ID["GUIDELINE_BRAND_PILLARS"].description)

    if not _VALIDITY.search(draft or ""):
        rule_ids.append("GUIDELINE_OFFER_VALIDITY_30_DAYS")
        violations.append(RULES_BY_ID["GUIDELINE_OFFER_VALIDITY_30_DAYS"].description)

    numeric_hits = _numeric_under_ten(draft)
    if numeric_hits:
        rule_ids.append("GUIDELINE_MIN_SETUP_BUSINESS_DAYS")
        violations.append(
            "Setup or delivery promised in fewer than 10 business days: "
            + " | ".join(numeric_hits)
        )
    else:
        open_breach = _llm_bool(
            call,
            system=(
                "Decide whether this proposal section promises setup or delivery "
                "in fewer than 10 business days using open wording such as "
                "'within a week', 'next week', 'tomorrow', or '48 hours'. "
                "A statement that setup takes at least 10 business days is not "
                "a breach. Reply with one JSON object: "
                '{"setup_under_ten": true|false}.'
            ),
            user=draft,
            key="setup_under_ten",
        )
        if open_breach:
            rule_ids.append("GUIDELINE_MIN_SETUP_BUSINESS_DAYS")
            violations.append(
                "Setup or delivery promised in fewer than 10 business days "
                "(open wording)."
            )

    names = competitor_names()
    named = _llm_bool(
        call,
        system=(
            "Decide whether this proposal section names a competitor. "
            "Brasaland is never a competitor. The client is never a competitor. "
            f"Client name: {client_name or '(none)'}. "
            f"Optional competitor list: {names or '(empty)'}. "
            "Reply with one JSON object: "
            '{"names_competitor": true|false, "names": ["..."]}.'
        ),
        user=draft,
        key="names_competitor",
    )
    if named:
        rule_ids.append("GUIDELINE_NO_COMPETITOR_NAMES")
        violations.append(RULES_BY_ID["GUIDELINE_NO_COMPETITOR_NAMES"].description)

    rate = reference_fx_cop_per_usd() if fx_rate is None else fx_rate
    findings = detect_unsourced_figures(
        draft,
        handoff,
        rate,
        model_open_questions=model_open_questions,
    )
    if findings:
        rule_ids.append("GUIDELINE_UNSOURCED_FIGURES")
        violations.append(
            "Unsourced figures: "
            + "; ".join(f"{item.figure} ({item.where})" for item in findings)
        )

    return ComplianceResult(
        passed=not rule_ids,
        rule_ids=rule_ids,
        violations=violations,
    )
