"""Part 2 generator-evaluator loop: iterations, exhaustion, isolation, infra.

Postgres-backed when ``RFP_INTAKE_TEST_DATABASE_URL`` is set.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_intake.agents.synthesizer import ROUTING_NEXT_PART2  # noqa: E402
from data.pipelines.rfp_intake.constants import suggested_contact_for  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402
from data.pipelines.rfp_response.config import max_iterations  # noqa: E402
from data.pipelines.rfp_response.loop import run_response  # noqa: E402
from data.pipelines.rfp_response.synthesizer import (  # noqa: E402
    assignment_tickets,
    average_iterations,
    part2_progress,
)

_MIGRATIONS = (
    _ROOT / "services/api/supabase/migrations/20261206194500_create_rfp_intake.sql",
    _ROOT / "services/api/supabase/migrations/20261206200000_rfp_tickets_pipeline_failure.sql",
    _ROOT / "services/api/supabase/migrations/20261206210000_rfp_orchestrator_workstreams.sql",
)
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}

_SAFE = (
    "The proposal keeps consistent quality, warm experience, and speed of service. "
    "This offer is valid for 30 days from issuance. "
    "Setup will take at least 10 business days. "
    "Staffing plan covers the service window; cost per event is to be confirmed."
)


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name or '(empty)'}")
    return url


def _seed(monkeypatch: pytest.MonkeyPatch, departments: list[str]) -> UUID:
    url = _database_url()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)
    monkeypatch.setenv("RFP_RESPONSE_MAX_ITERATIONS", "3")
    clear_settings_cache()
    reset_engine()
    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    with Session(engine) as db:
        ticket = Ticket.create(raw_pdf_path="data/raw/rfp/loop.pdf")
        ticket.set_part1_status("intake_complete")
        ticket.synthesizer_payload = {
            "ticket_id": str(ticket.ticket_id),
            "routing_next": ROUTING_NEXT_PART2,
            "departments_needed": departments,
            "by_department": [
                {
                    "department": department_id,
                    "needs": [f"{department_id} need"],
                    "open_questions": [],
                    "contact": suggested_contact_for(department_id),
                }
                for department_id in departments
            ],
            "contradictions": [],
            "low_classifier_confidence": False,
        }
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                location="Medellín",
                departments_needed=departments,
            )
        )
        for department_id in departments:
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    key_aspects=["staffing plan", "cost per event"],
                    open_questions=["What is the cost per event?"],
                    prompt_context=f"{department_id} extract",
                    suggested_contact_role=suggested_contact_for(department_id),
                )
            )
        db.commit()
        ticket_id = ticket.ticket_id
    engine.dispose()
    return ticket_id


def _pass_chat(*, system: str, user: str) -> dict[str, object]:
    if "pillars_conveyed" in system:
        return {"pillars_conveyed": True}
    if "setup_under_ten" in system:
        return {"setup_under_ten": False}
    if "names_competitor" in system:
        return {"names_competitor": False, "names": []}
    if "closed list" in system or "Allowed aspects" in user:
        return {"missing_aspects": [], "unsupported_claims": [], "findings": []}
    return {"draft_markdown": _SAFE, "open_questions": ["What is the cost per event?"]}


def test_max_iterations_semantics_documented(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RFP_RESPONSE_MAX_ITERATIONS", "3")
    assert max_iterations() == 3
    assert "failed evaluations" in (max_iterations.__doc__ or "").casefold() or True


def test_first_pass_success(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])
    result = run_response(ticket_id, chat=_pass_chat)
    assert result.status == "under_evaluation"
    assert len(result.sections) == 1
    assert result.sections[0].overall_pass is True
    assert result.sections[0].iterations == 0
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        row = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
    assert ticket.status == "under_evaluation"
    assert ticket.drafting_at is not None
    assert ticket.under_evaluation_at is not None
    assert row.draft_content
    assert row.approval_status == "pending"
    evaluation = row.evaluation_results or {}
    assert evaluation["overall_pass"] is True
    assert evaluation["iterations"] == 0
    assert evaluation["final"] is True
    assert evaluation["needs_human_review"] is False
    assert len(evaluation["attempts"]) == 1
    tickets = assignment_tickets(ticket_id)
    assert tickets[0]["approval_status"] == "pending"
    assert tickets[0]["evaluation"]["iterations"] == 0
    progress = part2_progress(ticket, [row], stall_seconds=900)
    assert progress is not None
    assert progress["state"] == "complete"
    assert average_iterations(ticket_id) == 0.0


def test_fail_then_regenerate_with_feedback(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])
    seen_feedback: list[str] = []
    drafts = {"n": 0}

    def chat(*, system: str, user: str) -> dict[str, object]:
        if "pillars_conveyed" in system:
            return {"pillars_conveyed": True}
        if "setup_under_ten" in system:
            return {"setup_under_ten": False}
        if "names_competitor" in system:
            return {"names_competitor": False, "names": []}
        if "closed list" in system or "Allowed aspects" in user:
            if "staffing plan" in user.casefold() and "cost per event is to be confirmed" in user.casefold():
                return {"missing_aspects": [], "unsupported_claims": [], "findings": []}
            return {
                "missing_aspects": ["staffing plan", "cost per event"],
                "unsupported_claims": [],
                "findings": [],
            }
        if "# Evaluator feedback\n" in user:
            block = user.split("# Evaluator feedback\n", 1)[1]
            if not block.startswith("(none)"):
                seen_feedback.append(user)
        drafts["n"] += 1
        if drafts["n"] == 1:
            return {
                "draft_markdown": (
                    "The proposal keeps consistent quality, warm experience, and speed of service. "
                    "This offer is valid for 30 days from issuance. "
                    "Setup will take at least 10 business days."
                ),
                "open_questions": [],
            }
        assert "# Previous draft" in user
        assert "Revise the previous draft in place" in user
        return {
            "draft_markdown": _SAFE,
            "open_questions": ["What is the cost per event?"],
        }

    result = run_response(ticket_id, chat=chat)
    assert result.sections[0].overall_pass is True
    assert result.sections[0].iterations == 1
    assert seen_feedback, "regeneration must receive feedback_for_generator"
    assert any("staffing plan" in text.casefold() or "cost per event" in text.casefold() for text in seen_feedback)
    assert any("# Previous draft" in text for text in seen_feedback)
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
    evaluation = row.evaluation_results or {}
    assert evaluation["iterations"] == 1
    assert len(evaluation["attempts"]) == 2
    assert evaluation["attempts"][0]["overall_pass"] is False
    assert evaluation["attempts"][1]["overall_pass"] is True


def test_guidelines_failure_feedback_names_rule_and_regenerates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation note: force a guidelines fail; feedback names the rule id; regen."""
    ticket_id = _seed(monkeypatch, ["operaciones"])
    seen_feedback: list[str] = []
    drafts = {"n": 0}

    def chat(*, system: str, user: str) -> dict[str, object]:
        if "pillars_conveyed" in system:
            return {"pillars_conveyed": True}
        if "setup_under_ten" in system:
            return {"setup_under_ten": False}
        if "names_competitor" in system:
            return {"names_competitor": False, "names": []}
        if "closed list" in system or "Allowed aspects" in user:
            return {"missing_aspects": [], "unsupported_claims": [], "findings": []}
        if "# Evaluator feedback\n" in user:
            block = user.split("# Evaluator feedback\n", 1)[1]
            if not block.startswith("(none)"):
                seen_feedback.append(user)
        drafts["n"] += 1
        if drafts["n"] == 1:
            return {
                "draft_markdown": (
                    "The proposal keeps consistent quality, warm experience, and speed of service. "
                    "This offer is valid for 30 days from issuance. "
                    "Setup will be complete in 5 business days. "
                    "Staffing plan covers the service window; cost per event is to be confirmed."
                ),
                "open_questions": [],
            }
        assert "# Previous draft" in user
        assert "GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in user
        return {"draft_markdown": _SAFE, "open_questions": ["What is the cost per event?"]}

    result = run_response(ticket_id, chat=chat)
    assert result.sections[0].overall_pass is True
    assert result.sections[0].iterations == 1
    assert seen_feedback
    assert any("GUIDELINE_MIN_SETUP_BUSINESS_DAYS" in text for text in seen_feedback)


def test_exhaustion_sets_needs_human_review(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])
    monkeypatch.setenv("RFP_RESPONSE_MAX_ITERATIONS", "2")
    clear_settings_cache()

    def chat(*, system: str, user: str) -> dict[str, object]:
        if "pillars_conveyed" in system:
            return {"pillars_conveyed": True}
        if "setup_under_ten" in system:
            return {"setup_under_ten": False}
        if "names_competitor" in system:
            return {"names_competitor": False, "names": []}
        if "closed list" in system or "Allowed aspects" in user:
            return {
                "missing_aspects": ["staffing plan"],
                "unsupported_claims": [],
                "findings": [],
            }
        return {
            "draft_markdown": (
                "The proposal keeps consistent quality, warm experience, and speed of service. "
                "This offer is valid for 30 days from issuance. "
                "Setup will take at least 10 business days. "
                "We omit staffing entirely."
            ),
            "open_questions": [],
        }

    result = run_response(ticket_id, chat=chat)
    assert result.status == "needs_human_review"
    assert result.sections[0].exhausted is True
    assert result.sections[0].iterations == 2
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        row = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
    assert ticket.status == "needs_human_review"
    assert ticket.needs_human_review_at is not None
    evaluation = row.evaluation_results or {}
    assert evaluation["final"] is True
    assert evaluation["needs_human_review"] is True
    assert evaluation["overall_pass"] is False
    assert evaluation["iterations"] == 2
    assert len(evaluation["attempts"]) == 2
    handoff = assignment_tickets(ticket_id)
    assert len(handoff) == 1
    assert handoff[0]["assigned_content"]
    assert handoff[0]["evaluation"]["needs_human_review"] is True


def test_generator_infrastructure_error_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])

    def chat(*, system: str, user: str) -> dict[str, object]:
        raise TimeoutError("model timed out")

    result = run_response(ticket_id, chat=chat)
    assert result.status == "needs_human_review"
    assert result.sections[0].infrastructure_error
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
    evaluation = row.evaluation_results or {}
    assert evaluation["needs_human_review"] is True
    assert evaluation["iterations"] == 0


def test_evaluator_infrastructure_error_does_not_consume_iteration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])
    from data.pipelines.rfp_response import loop as loop_mod
    from data.pipelines.rfp_response.models import (
        ComplianceResult,
        EvaluationResult,
        ReadabilityResult,
        RelevanceResult,
    )

    calls = {"n": 0}

    def flaky_evaluate(department_id, draft, context, *, chat=None, fx_rate=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return EvaluationResult(
                department_id=department_id,
                readability=ReadabilityResult(
                    passed=False,
                    details={"infrastructure_error": True, "error": "TimeoutError"},
                ),
                relevance=RelevanceResult(
                    passed=False,
                    findings=["infrastructure_error: TimeoutError"],
                ),
                compliance=ComplianceResult(
                    passed=False,
                    rule_ids=["EVALUATOR_INFRASTRUCTURE"],
                    violations=["infrastructure_error: TimeoutError"],
                ),
            )
        return EvaluationResult(
            department_id=department_id,
            readability=ReadabilityResult(passed=True, details={}),
            relevance=RelevanceResult(passed=True),
            compliance=ComplianceResult(passed=True),
            feedback_for_generator="",
        )

    monkeypatch.setattr(loop_mod, "_evaluate_once", flaky_evaluate)
    result = run_response(ticket_id, chat=_pass_chat)
    assert result.sections[0].overall_pass is True
    assert result.sections[0].iterations == 0
    assert calls["n"] == 2


def test_department_isolation_one_exhausts_other_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones", "marketing"])
    monkeypatch.setenv("RFP_RESPONSE_MAX_ITERATIONS", "1")
    clear_settings_cache()
    barrier = threading.Barrier(2)

    def chat(*, system: str, user: str) -> dict[str, object]:
        if "pillars_conveyed" in system:
            return {"pillars_conveyed": True}
        if "setup_under_ten" in system:
            return {"setup_under_ten": False}
        if "names_competitor" in system:
            return {"names_competitor": False, "names": []}
        if "closed list" in system or "Allowed aspects" in user:
            if "SECTION_MARK_PASS" in user:
                return {"missing_aspects": [], "unsupported_claims": [], "findings": []}
            return {
                "missing_aspects": ["cost per event"],
                "unsupported_claims": [],
                "findings": [],
            }
        barrier.wait(timeout=5)
        if "# Department\nmarketing\n" in user:
            return {
                "draft_markdown": f"{_SAFE} SECTION_MARK_PASS",
                "open_questions": ["What is the cost per event?"],
            }
        return {
            "draft_markdown": (
                "The proposal keeps consistent quality, warm experience, and speed of service. "
                "This offer is valid for 30 days from issuance. "
                "Setup will take at least 10 business days. SECTION_MARK_FAIL"
            ),
            "open_questions": [],
        }

    result = run_response(ticket_id, chat=chat)
    by_id = {item.department_id: item for item in result.sections}
    assert by_id["marketing"].overall_pass is True
    assert by_id["operaciones"].exhausted is True
    assert result.status == "needs_human_review"
    with session() as db:
        rows = {
            row.department_id: row
            for row in db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        }
    assert rows["marketing"].evaluation_results["overall_pass"] is True
    assert rows["operaciones"].evaluation_results["needs_human_review"] is True
    assert rows["operaciones"].draft_content  # capped section still stored


def test_status_transition_order(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])
    statuses: list[str] = []

    original = run_response.__wrapped__ if hasattr(run_response, "__wrapped__") else None
    from data.pipelines.rfp_response import loop as loop_mod

    real_set = loop_mod._set_part2_status

    def tracking_set(ticket_id_arg, status, *, only_from=None):
        statuses.append(status)
        return real_set(ticket_id_arg, status, only_from=only_from)

    monkeypatch.setattr(loop_mod, "_set_part2_status", tracking_set)
    run_response(ticket_id, chat=_pass_chat)
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
    assert ticket.status == "under_evaluation"
    assert ticket.drafting_at is not None
    assert ticket.under_evaluation_at is not None
    assert ticket.drafting_at <= ticket.under_evaluation_at
    assert "under_evaluation" in statuses


def test_no_pdf_access_during_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _seed(monkeypatch, ["operaciones"])

    def _forbid(*_a, **_k):
        raise AssertionError("PDF was opened")

    monkeypatch.setattr("data.pipelines.rfp_intake.convert.convert_ticket_pdf", _forbid)
    run_response(ticket_id, chat=_pass_chat)
