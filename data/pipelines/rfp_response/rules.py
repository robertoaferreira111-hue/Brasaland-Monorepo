"""BRIEFING §5 compliance rules for Part 2.

``deterministic`` means a later checker can apply a closed string or number
rule without a model: both currency codes, the three pillar phrases, and a
30-day validity statement.

``llm`` means the wording is open. Setup promises ("next week", "48 hours")
and competitor names (BRIEFING gives no name list) are not closed patterns.

The $50,000 USD/year CEO approval is Part 3. It is documented here and is
not a Part 2 rule id.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

Judgment = Literal["deterministic", "llm"]

PART3_CEO_APPROVAL_NOTE: Final[str] = (
    "Estimated contracts above $50,000 USD/year require Mariana Restrepo (CEO) "
    "to approve before the final document is generated. That rule is Part 3 "
    "and is not encoded as a Part 2 compliance rule."
)


@dataclass(frozen=True, slots=True)
class GuidelineRule:
    rule_id: str
    description: str
    judgment: Judgment


GUIDELINE_RULES: Final[tuple[GuidelineRule, ...]] = (
    GuidelineRule(
        rule_id="GUIDELINE_PRICE_BOTH_CURRENCIES",
        description="Every price must be expressed in both COP and USD.",
        judgment="deterministic",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_BRAND_PILLARS",
        description=(
            "The proposal mentions, at least once, the three brand pillars: "
            "consistent quality, warm experience, and speed of service."
        ),
        judgment="deterministic",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_MIN_SETUP_BUSINESS_DAYS",
        description=(
            "No section may promise setup or delivery in fewer than 10 business days."
        ),
        judgment="llm",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_NO_COMPETITOR_NAMES",
        description="No proposal may mention competitors by name.",
        judgment="llm",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_OFFER_VALIDITY_30_DAYS",
        description="Every proposal includes an offer validity period of 30 days from issuance.",
        judgment="deterministic",
    ),
)

RULES_BY_ID: Final[dict[str, GuidelineRule]] = {
    rule.rule_id: rule for rule in GUIDELINE_RULES
}
