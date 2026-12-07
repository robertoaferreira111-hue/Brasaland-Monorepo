"""Part 2 contract: status writer, claim, reprocess guard, evaluation JSON, rules.

No database and no model calls. The claim UPDATE is asserted as SQL text.
Live Postgres was not available when this file was added.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.agents.synthesizer import ROUTING_NEXT_PART2  # noqa: E402
from data.pipelines.rfp_intake.constants import (  # noqa: E402
    PART2_STATUSES,
    PART3_STATUSES,
    DomainConstraintError,
)
from data.pipelines.rfp_intake.models import DepartmentSection, Ticket  # noqa: E402
from data.pipelines.rfp_intake import runner as runner_mod  # noqa: E402
from data.pipelines.rfp_response.claim import (  # noqa: E402
    CLAIM_LOCK_SQL,
    CLAIM_UPDATE_SQL,
    ClaimRejected,
    ClaimSnapshot,
    apply_claim,
)
from data.pipelines.rfp_response.config import (  # noqa: E402
    interpret_readability,
    max_flesch_kincaid_grade,
    max_gunning_fog,
    max_iterations,
)
from data.pipelines.rfp_response.models import (  # noqa: E402
    ComplianceResult,
    EvaluationResult,
    ReadabilityResult,
    RelevanceResult,
)
from data.pipelines.rfp_response.reprocess import (  # noqa: E402
    ReprocessRefused,
    assert_reprocess_allowed,
)
from data.pipelines.rfp_response.rules import (  # noqa: E402
    GUIDELINE_RULES,
    PART3_CEO_APPROVAL_NOTE,
    RULES_BY_ID,
)

_NOW = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)


def _ready(**overrides: object) -> ClaimSnapshot:
    data: dict[str, object] = {
        "status": "intake_complete",
        "routing_next": ROUTING_NEXT_PART2,
        "pipeline_error": None,
        "analyzing_at": _NOW - timedelta(minutes=5),
        "updated_at": _NOW,
        "created_at": _NOW - timedelta(minutes=5),
    }
    data.update(overrides)
    return ClaimSnapshot(**data)


def _section(ticket: Ticket, **overrides: object) -> DepartmentSection:
    data: dict[str, object] = {
        "ticket_id": ticket.ticket_id,
        "department_id": "marketing",
        "key_aspects": ["Brand terms"],
        "open_questions": [],
    }
    data.update(overrides)
    return DepartmentSection.create(**data)


def test_part2_status_writer_stamps_only_its_column() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    drafting_at = _NOW
    ticket.set_part2_status("drafting", at=drafting_at)
    assert ticket.status == "drafting"
    assert ticket.drafting_at == drafting_at
    assert ticket.under_evaluation_at is None
    assert ticket.needs_human_review_at is None

    review_at = _NOW + timedelta(minutes=1)
    ticket.set_part2_status("under_evaluation", at=review_at)
    assert ticket.status == "under_evaluation"
    assert ticket.under_evaluation_at == review_at
    assert ticket.drafting_at == drafting_at

    human_at = _NOW + timedelta(minutes=2)
    ticket.set_part2_status("needs_human_review", at=human_at)
    assert ticket.status == "needs_human_review"
    assert ticket.needs_human_review_at == human_at
    assert ticket.waiting_for_approval_at is None
    assert ticket.done_at is None


def test_part2_status_writer_rejects_part1_and_part3() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    for status in ("analyzing", "intake_complete", "discarded", *sorted(PART3_STATUSES)):
        with pytest.raises(DomainConstraintError, match="Part 2 cannot set"):
            ticket.set_part2_status(status)
    assert ticket.status == "analyzing"
    for status in sorted(PART2_STATUSES):
        with pytest.raises(DomainConstraintError, match="Part 1 cannot set"):
            ticket.set_part1_status(status)


def test_claim_requires_intake_complete_and_routing_flag() -> None:
    claimed = apply_claim(_ready(), now=_NOW, stall_seconds=900)
    assert claimed.status == "drafting"
    assert claimed.drafting_at == _NOW

    cases = {
        "discarded": _ready(status="discarded"),
        "failed": _ready(status="analyzing", pipeline_error="RuntimeError: boom"),
        "stalled": _ready(
            status="analyzing",
            pipeline_error=None,
            analyzing_at=_NOW - timedelta(seconds=901),
        ),
        "not_intake_complete": _ready(status="analyzing", pipeline_error=None),
        "missing_routing_flag": _ready(routing_next=None),
        "not_intake_complete_part3": _ready(status="waiting_for_approval"),
    }
    expected = {
        "discarded": "discarded",
        "failed": "failed",
        "stalled": "stalled",
        "not_intake_complete": "not_intake_complete",
        "missing_routing_flag": "missing_routing_flag",
        "not_intake_complete_part3": "not_intake_complete",
    }
    messages: set[str] = set()
    for name, snapshot in cases.items():
        with pytest.raises(ClaimRejected) as caught:
            apply_claim(snapshot, now=_NOW, stall_seconds=900)
        assert caught.value.code == expected[name]
        messages.add(caught.value.code)
    assert messages == {
        "discarded",
        "failed",
        "stalled",
        "not_intake_complete",
        "missing_routing_flag",
    }


def test_second_claim_cannot_start_another_pipeline() -> None:
    first = apply_claim(_ready(), now=_NOW, stall_seconds=900)
    with pytest.raises(ClaimRejected) as caught:
        apply_claim(first, now=_NOW + timedelta(seconds=1), stall_seconds=900)
    assert caught.value.code == "already_claimed"
    assert "drafting" in str(caught.value)


def test_claim_sql_is_a_conditional_update_under_a_row_lock() -> None:
    assert "FOR UPDATE" in CLAIM_LOCK_SQL
    assert "status = 'intake_complete'" in CLAIM_UPDATE_SQL
    assert "proposal_generation_queue" not in CLAIM_UPDATE_SQL
    assert ":routing_next" in CLAIM_UPDATE_SQL
    assert "pipeline_error IS NULL" in CLAIM_UPDATE_SQL
    assert "RETURNING ticket_id" in CLAIM_UPDATE_SQL
    assert ROUTING_NEXT_PART2 == "proposal_generation_queue"


def test_reprocess_allows_part1_and_refuses_after_part2() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    section = _section(ticket)
    for status in ("analyzing", "discarded", "intake_complete"):
        ticket.set_part1_status(status, at=_NOW)
        assert_reprocess_allowed(ticket, [section])

    ticket.set_part2_status("drafting", at=_NOW)
    with pytest.raises(ReprocessRefused, match="left intake_complete"):
        assert_reprocess_allowed(ticket, [section])

    still_intake = Ticket.create(raw_pdf_path="data/raw/rfp/y.pdf")
    still_intake.set_part1_status("intake_complete", at=_NOW)
    drafted = _section(still_intake, draft_content="Draft paragraph.")
    with pytest.raises(ReprocessRefused, match="draft_content"):
        assert_reprocess_allowed(still_intake, [drafted])

    evaluated = _section(
        still_intake,
        evaluation_results={"overall_pass": False},
    )
    with pytest.raises(ReprocessRefused, match="evaluation_results"):
        assert_reprocess_allowed(still_intake, [evaluated])


def test_run_intake_does_not_record_reprocess_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[object] = []

    def _refuse(ticket_id: object) -> None:
        raise ReprocessRefused(uuid4(), "status is drafting")

    monkeypatch.setattr(runner_mod, "refuse_reprocess", _refuse)
    monkeypatch.setattr(
        runner_mod,
        "_record_failure",
        lambda *args, **kwargs: recorded.append(args),
    )
    with pytest.raises(ReprocessRefused):
        runner_mod.run_intake(uuid4())
    assert recorded == []


def test_evaluation_result_serializes_and_derives_overall_pass() -> None:
    passed = EvaluationResult(
        department_id="procurement",
        readability=ReadabilityResult(passed=True, score=9.2, details={"gunning_fog": 10.1}),
        relevance=RelevanceResult(passed=True, missing_aspects=[]),
        compliance=ComplianceResult(passed=True, rule_ids=[], violations=[]),
        overall_pass=False,
        feedback_for_generator="",
        iterations=2,
    )
    column = passed.to_column()
    assert column["overall_pass"] is True
    assert column["readability"]["pass"] is True
    assert column["relevance"]["missing_aspects"] == []
    assert column["compliance"]["rule_ids"] == []
    assert column["iterations"] == 2
    assert "passed" not in column["readability"]

    failed = EvaluationResult(
        department_id="operaciones",
        readability=ReadabilityResult(passed=True, score=8.0, details={}),
        relevance=RelevanceResult(passed=False, missing_aspects=["setup time"]),
        compliance=ComplianceResult(passed=True, rule_ids=[], violations=[]),
        overall_pass=True,
        feedback_for_generator="Name the setup time from the RFP.",
        iterations=1,
    )
    stored = failed.to_column()
    assert stored["overall_pass"] is False
    assert stored["relevance"]["pass"] is False
    round_trip = EvaluationResult.model_validate(stored)
    assert round_trip.overall_pass is False
    assert round_trip.iterations == 1
    snap = failed.attempt_snapshot(1)
    assert snap.feedback_for_generator == "Name the setup time from the RFP."
    assert snap.missing_aspects == ["setup time"]


def test_rule_registry_matches_briefing_section_5() -> None:
    assert [rule.rule_id for rule in GUIDELINE_RULES] == [
        "GUIDELINE_PRICE_BOTH_CURRENCIES",
        "GUIDELINE_BRAND_PILLARS",
        "GUIDELINE_MIN_SETUP_BUSINESS_DAYS",
        "GUIDELINE_NO_COMPETITOR_NAMES",
        "GUIDELINE_OFFER_VALIDITY_30_DAYS",
        "GUIDELINE_UNSOURCED_FIGURES",
    ]
    assert set(RULES_BY_ID) == {rule.rule_id for rule in GUIDELINE_RULES}
    for rule in GUIDELINE_RULES:
        assert rule.description
        assert rule.judgment in {"deterministic", "llm"}
    assert RULES_BY_ID["GUIDELINE_PRICE_BOTH_CURRENCIES"].judgment == "deterministic"
    assert RULES_BY_ID["GUIDELINE_BRAND_PILLARS"].judgment == "deterministic"
    assert RULES_BY_ID["GUIDELINE_OFFER_VALIDITY_30_DAYS"].judgment == "deterministic"
    assert RULES_BY_ID["GUIDELINE_UNSOURCED_FIGURES"].judgment == "deterministic"
    assert "2.3" in RULES_BY_ID["GUIDELINE_UNSOURCED_FIGURES"].description
    assert RULES_BY_ID["GUIDELINE_MIN_SETUP_BUSINESS_DAYS"].judgment == "llm"
    assert RULES_BY_ID["GUIDELINE_NO_COMPETITOR_NAMES"].judgment == "llm"
    assert "$50,000" in PART3_CEO_APPROVAL_NOTE
    assert "Part 3" in PART3_CEO_APPROVAL_NOTE
    blob = " ".join(rule.description for rule in GUIDELINE_RULES)
    assert "50,000" not in blob
    assert "CEO" not in blob


def test_readability_thresholds_and_short_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RFP_RESPONSE_MAX_ITERATIONS", raising=False)
    monkeypatch.delenv("RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE", raising=False)
    monkeypatch.delenv("RFP_RESPONSE_MAX_GUNNING_FOG", raising=False)
    assert max_iterations() == 3
    assert max_flesch_kincaid_grade() == 14
    assert max_gunning_fog() == 17

    short = interpret_readability(
        {"computable": False, "reason": "text_too_short", "word_count": 40}
    )
    short_column = short.model_dump(by_alias=True)
    assert short.passed is True
    assert short_column["pass"] is True
    assert short_column["details"]["reason"] == "text_too_short"
    assert short_column["details"]["non_failing"] is True

    ok = interpret_readability(
        {
            "computable": True,
            "flesch_kincaid_grade": 14,
            "gunning_fog_score": 17,
        }
    )
    assert ok.passed is True
    assert ok.score == 14

    over = interpret_readability(
        {
            "computable": True,
            "flesch_kincaid_grade": 14.1,
            "gunning_fog_score": 10,
        }
    )
    assert over.passed is False
    assert over.details["over_threshold"] == ["flesch_kincaid_grade"]

    monkeypatch.setenv("RFP_RESPONSE_MAX_ITERATIONS", "5")
    monkeypatch.setenv("RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE", "10")
    monkeypatch.setenv("RFP_RESPONSE_MAX_GUNNING_FOG", "11")
    assert max_iterations() == 5
    tightened = interpret_readability(
        {
            "computable": True,
            "flesch_kincaid_grade": 11,
            "gunning_fog_score": 11,
        }
    )
    assert tightened.passed is False
    assert tightened.details["max_flesch_kincaid_grade"] == 10
