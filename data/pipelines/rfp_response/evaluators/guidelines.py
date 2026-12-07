"""BRIEFING §5 checks that do not rewrite the draft.

Pillar phrases are matched after case folding and after ``*``, ``_``, and
backtick emphasis is removed, so ``**consistent quality**`` is the same phrase.

``GUIDELINE_NO_COMPETITOR_NAMES`` stays on the registry and is not failed here.
BRIEFING §5 gives no competitor list, so a closed check would invent one.

A missing 10-business-day sentence is not a violation. The rule fails only
when the draft promises setup or delivery in fewer than 10 business days.
"""

from __future__ import annotations

import re

from data.pipelines.rfp_response.models import ComplianceResult
from data.pipelines.rfp_response.rules import RULES_BY_ID

_EMPHASIS = re.compile(r"[*_`]+")
_PILLARS = ("consistent quality", "warm experience", "speed of service")
_VALIDITY = re.compile(r"\b30(?:\s*-\s*|\s+)days?\b", re.IGNORECASE)
_USD_AMOUNT = re.compile(
    r"(?:USD|US\$|\$)\s*\d|\d[\d,]*(?:\.\d+)?\s*USD",
    re.IGNORECASE,
)
_COP_AMOUNT = re.compile(r"COP\s*\d|\d[\d,]*(?:\.\d+)?\s*COP", re.IGNORECASE)
_BUSINESS_DAYS = re.compile(r"\b(\d+)\s+business\s+days\b", re.IGNORECASE)
_HOURS = re.compile(r"\b(\d+)\s+hours?\b", re.IGNORECASE)
_SOON = re.compile(r"\b(?:tomorrow|next week|next day)\b", re.IGNORECASE)


def normalize_emphasis(text: str) -> str:
    """Case-folded text with markdown emphasis markers removed."""
    return _EMPHASIS.sub("", text or "").casefold()


def pillars_present(text: str) -> bool:
    """True when all three pillar phrases are present, ignoring emphasis."""
    normalized = normalize_emphasis(text)
    return all(pillar in normalized for pillar in _PILLARS)


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", text or "") if part.strip()]


def _under_ten_business_days(text: str) -> bool:
    for sentence in _sentences(text):
        lowered = sentence.casefold()
        if "setup" not in lowered and "delivery" not in lowered:
            continue
        if _SOON.search(sentence):
            return True
        if _HOURS.search(sentence):
            return True
        for match in _BUSINESS_DAYS.finditer(sentence):
            if int(match.group(1)) < 10:
                return True
    return False


def evaluate_guidelines(draft: str) -> ComplianceResult:
    """Apply the closed BRIEFING checks. Does not edit ``draft``."""
    rule_ids: list[str] = []
    violations: list[str] = []
    if not pillars_present(draft):
        rule_ids.append("GUIDELINE_BRAND_PILLARS")
        violations.append(RULES_BY_ID["GUIDELINE_BRAND_PILLARS"].description)
    if not _VALIDITY.search(draft or ""):
        rule_ids.append("GUIDELINE_OFFER_VALIDITY_30_DAYS")
        violations.append(RULES_BY_ID["GUIDELINE_OFFER_VALIDITY_30_DAYS"].description)
    has_usd = bool(_USD_AMOUNT.search(draft or ""))
    has_cop = bool(_COP_AMOUNT.search(draft or ""))
    if has_usd != has_cop:
        rule_ids.append("GUIDELINE_PRICE_BOTH_CURRENCIES")
        violations.append(RULES_BY_ID["GUIDELINE_PRICE_BOTH_CURRENCIES"].description)
    if _under_ten_business_days(draft):
        rule_ids.append("GUIDELINE_MIN_SETUP_BUSINESS_DAYS")
        violations.append(RULES_BY_ID["GUIDELINE_MIN_SETUP_BUSINESS_DAYS"].description)
    return ComplianceResult(
        passed=not rule_ids,
        rule_ids=rule_ids,
        violations=violations,
    )
