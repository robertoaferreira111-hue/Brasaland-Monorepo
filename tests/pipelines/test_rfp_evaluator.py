"""Part 2 evaluators. Relevance's model call is mocked."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from data.pipelines.rfp_response.evaluators import evaluate_section  # noqa: E402
from data.pipelines.rfp_response.evaluators.guidelines import (  # noqa: E402
    evaluate_guidelines,
    pillars_present,
)
from data.pipelines.rfp_response.evaluators.readability import (  # noqa: E402
    evaluate_readability,
    plain_proposal_text,
)
from data.pipelines.rfp_response.evaluators.relevance import evaluate_relevance  # noqa: E402
from data.pipelines.rfp_response.figures import detect_unsourced_figures  # noqa: E402

_COMPLIANT = (
    "The proposal keeps consistent quality, warm experience, and speed of service. "
    "This offer is valid for 30 days from issuance. "
    "Setup will take at least 10 business days. "
    "The stated budget is USD 60,000 and COP 240,000,000 at the reference exchange rate."
)


def test_plain_text_makes_headings_and_bullets_sentences() -> None:
    plain = plain_proposal_text("## Offer\n\n- Capacity is open\n- Lead time is open")
    assert plain == "Offer. Capacity is open. Lead time is open."


def test_short_draft_is_not_a_readability_failure() -> None:
    result = evaluate_readability("Short note about the proposal.")
    assert result.passed is True
    assert result.details["reason"] == "text_too_short"


def test_bold_pillars_match_and_missing_pillars_fail() -> None:
    bold = (
        "The pillars are **consistent quality**, *warm experience*, and `speed of service`. "
        "This offer is valid for 30 days from issuance."
    )
    assert pillars_present(bold) is True
    passed = evaluate_guidelines(bold)
    assert passed.passed is True
    assert "GUIDELINE_BRAND_PILLARS" not in passed.rule_ids

    failed = evaluate_guidelines("This offer is valid for 30 days from issuance.")
    assert failed.passed is False
    assert failed.rule_ids == ["GUIDELINE_BRAND_PILLARS"]


def test_setup_under_ten_business_days_fails_and_the_floor_does_not() -> None:
    promised = evaluate_guidelines(
        _COMPLIANT + " Setup will be complete in 5 business days."
    )
    assert promised.passed is False
    assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in promised.rule_ids
    floor = evaluate_guidelines(
        _COMPLIANT + " No setup or delivery commitment is made for fewer than 10 business days."
    )
    assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" not in floor.rule_ids


def test_one_currency_fails() -> None:
    result = evaluate_guidelines(
        "The pillars are consistent quality, warm experience, and speed of service. "
        "This offer is valid for 30 days from issuance. The price is USD 500."
    )
    assert result.passed is False
    assert "GUIDELINE_PRICE_BOTH_CURRENCIES" in result.rule_ids


def test_cautious_draft_passes_relevance_and_an_unsupported_claim_fails() -> None:
    def cautious(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": ["budget is not stated"],
            "unsupported_claims": [],
        }

    passed = evaluate_relevance("Cost is to be confirmed.", "No budget.", chat=cautious)
    assert passed.passed is True
    assert passed.missing_aspects == ["budget is not stated"]
    assert passed.unsupported_claims == []

    def grounded(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": [],
            "unsupported_claims": ["The properties are beachfront."],
        }

    failed = evaluate_relevance("The resorts are beachfront.", "Florida resorts.", chat=grounded)
    assert failed.passed is False
    assert failed.unsupported_claims == ["The properties are beachfront."]


def test_evaluator_fail_path_names_the_briefing_rule() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {"missing_aspects": [], "unsupported_claims": []}

    result = evaluate_section(
        "marketing",
        "The price is USD 500.",
        "No budget in the handoff.",
        chat=chat,
    )
    assert result.compliance.passed is False
    assert "GUIDELINE_BRAND_PILLARS" in result.compliance.rule_ids
    assert result.overall_pass is False
    assert "GUIDELINE_BRAND_PILLARS" in result.feedback_for_generator
    column = result.to_column()
    assert column["relevance"]["unsupported_claims"] == []
    assert column["compliance"]["pass"] is False


def test_model_open_question_year_is_flagged_and_part1_question_is_not() -> None:
    handoff = "Deadline September 2, 2026."
    part1 = ["What volume applies to the September 2, 2026 deadline?"]
    model = ["When must the recipe be ready for the 2027 refresh?"]
    before_model = list(model)
    findings = detect_unsourced_figures(
        "Training time is to be confirmed.",
        handoff + "\n" + "\n".join(part1),
        model_open_questions=model,
    )
    assert model == before_model
    assert [item.figure for item in findings] == ["2027"]
    assert findings[0].where == "open_question"
