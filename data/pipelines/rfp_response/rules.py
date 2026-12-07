"""BRIEFING compliance rules for Part 2.

``deterministic`` means a closed string or number check decides the rule.
``llm`` means open wording needs a model, or a deterministic miss is followed
by a model paraphrase or open-phrase check.

BRIEFING §5 supplies the five named guidelines. ``GUIDELINE_UNSOURCED_FIGURES``
is derived from BRIEFING §2.3 (do not invent figures absent from the RFP) and
is applied through the Phase 2c detector.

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
            "consistent quality, warm experience, and speed of service. "
            "Exact wording passes; when exact wording is absent, a model may "
            "accept a clear paraphrase."
        ),
        judgment="deterministic",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_MIN_SETUP_BUSINESS_DAYS",
        description=(
            "No section may promise setup or delivery in fewer than 10 business days. "
            "Numeric day counts below 10 are closed; open phrases such as "
            "'within a week' or '48 hours' are judged by a model."
        ),
        judgment="llm",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_NO_COMPETITOR_NAMES",
        description=(
            "No proposal may mention competitors by name. Brasaland and the "
            "client are never competitors. An optional configured name list is "
            "empty by default."
        ),
        judgment="llm",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_OFFER_VALIDITY_30_DAYS",
        description="Every proposal includes an offer validity period of 30 days from issuance.",
        judgment="deterministic",
    ),
    GuidelineRule(
        rule_id="GUIDELINE_UNSOURCED_FIGURES",
        description=(
            "No draft or model-written open question may introduce a figure, "
            "price, volume, or date that is absent from the Part 1 handoff "
            "(BRIEFING §2.3). Derived from the Phase 2c detector."
        ),
        judgment="deterministic",
    ),
)

RULES_BY_ID: Final[dict[str, GuidelineRule]] = {
    rule.rule_id: rule for rule in GUIDELINE_RULES
}
