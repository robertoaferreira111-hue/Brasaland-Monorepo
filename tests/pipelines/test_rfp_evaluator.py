"""Part 2 evaluators. LLM calls are mocked except where noted."""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from data.pipelines.rfp_response.config import (  # noqa: E402
    max_flesch_kincaid_grade,
    max_gunning_fog,
)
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
from data.pipelines.rfp_response.rules import RULES_BY_ID  # noqa: E402

_SAFE = (
    "The proposal keeps consistent quality, warm experience, and speed of service. "
    "This offer is valid for 30 days from issuance. "
    "Setup will take at least 10 business days."
)
_COMPLIANT = (
    _SAFE
    + " The stated budget is USD 60,000 and COP 240,000,000 at the reference exchange rate."
)
_HANDOFF_BUDGET = "Budget USD 60,000. Reference rate 4000. COP 240000000."

_DENSE = (
    "Notwithstanding the aforementioned multidimensional operational contingencies, "
    "the interdepartmental synthesis of logistical, culinary, and contractual "
    "obligations necessitates a comprehensively articulated framework wherein "
    "stakeholders synchronize their interdependent deliverables. "
) * 12


def _guideline_chat(
    *,
    pillars_conveyed: bool = True,
    setup_under_ten: bool = False,
    names_competitor: bool = False,
):
    def chat(*, system: str, user: str) -> dict[str, object]:
        if "pillars_conveyed" in system:
            return {"pillars_conveyed": pillars_conveyed}
        if "setup_under_ten" in system:
            return {"setup_under_ten": setup_under_ten}
        if "names_competitor" in system:
            return {"names_competitor": names_competitor, "names": []}
        return {"missing_aspects": [], "unsupported_claims": [], "findings": []}

    return chat


def test_plain_text_makes_headings_and_bullets_sentences() -> None:
    plain = plain_proposal_text("## Offer\n\n- Capacity is open\n- Lead time is open")
    assert plain == "Offer. Capacity is open. Lead time is open."


def test_short_draft_is_not_a_readability_failure() -> None:
    result = evaluate_readability("Short note about the proposal.")
    assert result.passed is True
    assert result.details["reason"] == "text_too_short"


def test_dense_fixture_fails_readability() -> None:
    result = evaluate_readability(_DENSE)
    assert result.passed is False
    assert result.details.get("over_threshold")


def test_default_thresholds_are_fourteen_and_seventeen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE", raising=False)
    monkeypatch.delenv("RFP_RESPONSE_MAX_GUNNING_FOG", raising=False)
    assert max_flesch_kincaid_grade() == 14
    assert max_gunning_fog() == 17


def test_bold_pillars_match() -> None:
    bold = (
        "The pillars are **consistent quality**, *warm experience*, and `speed of service`. "
        "This offer is valid for 30 days from issuance."
    )
    assert pillars_present(bold) is True
    result = evaluate_guidelines(bold, chat=_guideline_chat())
    assert "GUIDELINE_BRAND_PILLARS" not in result.rule_ids


def test_pillar_paraphrase_handled_by_llm_fallback() -> None:
    paraphrase = (
        "We keep quality steady, serve guests warmly, and move the kitchen quickly. "
        "This offer is valid for 30 days from issuance."
    )
    accepted = evaluate_guidelines(
        paraphrase,
        chat=_guideline_chat(pillars_conveyed=True),
    )
    assert "GUIDELINE_BRAND_PILLARS" not in accepted.rule_ids
    rejected = evaluate_guidelines(
        paraphrase,
        chat=_guideline_chat(pillars_conveyed=False),
    )
    assert rejected.passed is False
    assert "GUIDELINE_BRAND_PILLARS" in rejected.rule_ids


def test_setup_under_ten_business_days_is_anchored_briefing_fail() -> None:
    draft = _SAFE + " Setup will be complete in 5 business days."
    result = evaluate_guidelines(
        draft,
        handoff=_HANDOFF_BUDGET,
        chat=_guideline_chat(),
    )
    assert result.passed is False
    assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in result.rule_ids
    column = result.model_dump(by_alias=True)
    assert column["pass"] is False


def test_open_setup_wording_uses_llm() -> None:
    draft = _SAFE + " We can finish setup within a week."
    result = evaluate_guidelines(
        draft,
        chat=_guideline_chat(setup_under_ten=True),
    )
    assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in result.rule_ids


def test_one_currency_fails_unless_counterpart_is_to_be_confirmed() -> None:
    one = evaluate_guidelines(
        "The pillars are consistent quality, warm experience, and speed of service. "
        "This offer is valid for 30 days from issuance. The price is USD 500.",
        chat=_guideline_chat(),
    )
    assert one.passed is False
    assert "GUIDELINE_PRICE_BOTH_CURRENCIES" in one.rule_ids

    ok = evaluate_guidelines(
        "The pillars are consistent quality, warm experience, and speed of service. "
        "This offer is valid for 30 days from issuance. "
        "The price is USD 500. The COP amount is to be confirmed.",
        chat=_guideline_chat(),
    )
    assert "GUIDELINE_PRICE_BOTH_CURRENCIES" not in ok.rule_ids


def test_competitor_detection_with_mocked_llm() -> None:
    result = evaluate_guidelines(
        _SAFE + " Unlike Rival Grill, we stay local.",
        client_name="Sunset Bay Resorts",
        chat=_guideline_chat(names_competitor=True),
    )
    assert result.passed is False
    assert "GUIDELINE_NO_COMPETITOR_NAMES" in result.rule_ids


def test_unsourced_figures_rule_id_is_registered() -> None:
    assert "GUIDELINE_UNSOURCED_FIGURES" in RULES_BY_ID
    result = evaluate_guidelines(
        _SAFE + " Fee is USD 999.",
        handoff="No budget.",
        chat=_guideline_chat(),
    )
    assert "GUIDELINE_UNSOURCED_FIGURES" in result.rule_ids
    assert "999" in " ".join(result.violations)


def test_relevance_fail_path_with_mocked_llm() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": ["exclusivity duration"],
            "unsupported_claims": [],
            "findings": ["Draft restates the client's late-submission rule."],
        }

    failed = evaluate_relevance(
        "Brand terms only.",
        "Ask for exclusivity duration.",
        key_aspects=["exclusivity duration"],
        open_questions=[],
        chat=chat,
    )
    assert failed.passed is False
    assert failed.missing_aspects == ["exclusivity duration"]
    assert failed.findings


def test_closed_set_rejects_out_of_list_aspect() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": ["planned launch date", "exclusivity duration"],
            "unsupported_claims": [],
            "findings": [],
        }

    result = evaluate_relevance(
        "Brand terms only.",
        "Handoff",
        key_aspects=["exclusivity duration"],
        open_questions=[],
        chat=chat,
    )
    assert result.missing_aspects == ["exclusivity duration"]
    assert any("out-of-set" in item.casefold() for item in result.findings)
    assert "planned launch date" not in result.missing_aspects


def test_compliance_language_never_counts_as_unsupported() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": [],
            "unsupported_claims": [
                "The offer is valid for 30 days from issuance.",
                "The brand pillars are consistent quality, warm experience, and speed of service.",
                "The reference exchange rate of 4,000 COP per USD is not supported by the handoff.",
            ],
            "findings": [],
        }

    result = evaluate_relevance(
        _SAFE,
        "Handoff",
        key_aspects=["brand terms"],
        chat=chat,
    )
    assert result.passed is True
    assert result.unsupported_claims == []
    assert any("compliance language" in item.casefold() for item in result.findings)


def test_deadline_aspect_becomes_finding_when_scope_covered() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": ["The submission deadline is September 2, 2026."],
            "unsupported_claims": [],
            "findings": [],
        }

    draft = (
        "Exclusive co-branded menu item across three resort properties. "
        "Brand terms and exclusivity cover concession operations. "
        "Staffing and training plans support the branded stands. "
        "Cost items are to be confirmed."
    )
    result = evaluate_relevance(
        draft,
        "Handoff",
        key_aspects=[
            "The co-branded signature menu item exclusive to Sunset Bay Resorts.",
            "The submission deadline is September 2, 2026.",
        ],
        chat=chat,
    )
    assert result.passed is True
    assert result.missing_aspects == []
    assert any("deadline" in item.casefold() for item in result.findings)


def test_unsupported_claim_fails_relevance() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": [],
            "unsupported_claims": ["The properties are beachfront."],
            "findings": [],
        }

    failed = evaluate_relevance(
        "The resorts are beachfront.",
        "Florida resorts.",
        key_aspects=["brand terms"],
        chat=chat,
    )
    assert failed.passed is False


def test_to_be_confirmed_aspect_is_not_a_relevance_failure() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {"missing_aspects": [], "unsupported_claims": [], "findings": []}

    passed = evaluate_relevance(
        "Cost per event is to be confirmed.",
        "Ask for cost per event.",
        key_aspects=["cost per event"],
        chat=chat,
    )
    assert passed.passed is True


def test_open_question_with_to_be_confirmed_is_addressed() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": ["What is the cost per event?"],
            "unsupported_claims": [],
            "findings": [],
        }

    result = evaluate_relevance(
        "Cost per event is to be confirmed.",
        "Need cost per event.",
        key_aspects=["staffing plan"],
        open_questions=["What is the cost per event?"],
        chat=chat,
    )
    assert result.passed is True
    assert result.missing_aspects == []
    assert any("to-be-confirmed" in item.casefold() for item in result.findings)


def test_missing_aspect_feedback_says_to_be_confirmed() -> None:
    def combined(*, system: str, user: str) -> dict[str, object]:
        if "closed list" in system or "Allowed aspects" in user:
            return {
                "missing_aspects": ["cost per event"],
                "unsupported_claims": [],
                "findings": [],
            }
        return _guideline_chat()(system=system, user=user)

    result = evaluate_section(
        "operaciones",
        _SAFE,
        "Need cost per event.",
        key_aspects=["cost per event"],
        open_questions=[],
        chat=combined,
    )
    assert "to-be-confirmed" in result.feedback_for_generator.casefold()
    assert "cost per event" in result.feedback_for_generator
    assert result.relevance.missing_aspects == ["cost per event"]


def test_2027_is_sourced_from_another_department_extract() -> None:
    ticket_handoff = (
        "Sunset Bay Resorts. September 2, 2026. "
        "marketing extract: 2027 guest experience refresh across three properties."
    )
    findings = detect_unsourced_figures(
        "Training time is to be confirmed.",
        ticket_handoff,
        model_open_questions=["When must the recipe be ready for the 2027 refresh?"],
    )
    assert findings == []


def test_combiner_overall_pass_and_feedback() -> None:
    result = evaluate_section(
        "operaciones",
        _SAFE + " Setup will be complete in 5 business days.",
        "Need setup times and cost per event.",
        key_aspects=["setup times"],
        chat=_guideline_chat(),
    )
    assert result.overall_pass is False
    assert result.compliance.passed is False
    assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in result.feedback_for_generator
    column = result.to_column()
    assert column["compliance"]["pass"] is False
    assert "unsupported_claims" in column["relevance"]


def test_evaluator_infrastructure_error_is_distinct() -> None:
    def boom(*, system: str, user: str) -> dict[str, object]:
        raise TimeoutError("model timed out")

    result = evaluate_section(
        "marketing",
        _SAFE,
        "Brand terms and exclusivity.",
        chat=boom,
    )
    assert result.overall_pass is False
    assert "infrastructure error" in result.feedback_for_generator.casefold()
    assert result.relevance.passed is False
    assert any(
        item.startswith("infrastructure_error:") for item in result.relevance.findings
    )


def test_evaluators_do_not_share_state_when_run_concurrently() -> None:
    barrier = threading.Barrier(2)

    def run(department_id: str, draft: str):
        barrier.wait(timeout=5)

        def chat(*, system: str, user: str) -> dict[str, object]:
            if "pillars_conveyed" in system:
                return {"pillars_conveyed": True}
            if "setup_under_ten" in system:
                return {"setup_under_ten": False}
            if "names_competitor" in system:
                return {"names_competitor": False, "names": []}
            return {"missing_aspects": [], "unsupported_claims": [], "findings": []}

        return evaluate_section(department_id, draft, "handoff", chat=chat)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ok = pool.submit(run, "marketing", _SAFE)
        bad = pool.submit(
            run,
            "operaciones",
            _SAFE + " Setup finishes in 5 business days.",
        )
        ok_result = ok.result()
        bad_result = bad.result()
    assert ok_result.overall_pass is True
    assert bad_result.overall_pass is False
    assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in bad_result.compliance.rule_ids
    assert ok_result.compliance.rule_ids == []


def test_model_open_question_year_is_flagged_and_part1_question_is_not() -> None:
    handoff = "Deadline September 2, 2026."
    part1 = ["What volume applies to the September 2, 2026 deadline?"]
    model = ["When must the recipe be ready for the 2027 refresh?"]
    findings = detect_unsourced_figures(
        "Training time is to be confirmed.",
        handoff + "\n" + "\n".join(part1),
        model_open_questions=model,
    )
    assert [item.figure for item in findings] == ["2027"]
    assert findings[0].where == "open_question"
