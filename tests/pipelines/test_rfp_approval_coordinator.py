"""Coordinator, arbitration, and the CEO gate. LLM calls are stubbed.

Postgres cases use ``RFP_INTAKE_TEST_DATABASE_URL`` (the name contains
``test``). No live model call is made.
"""

from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlmodel import select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_approval.arbitration import (  # noqa: E402
    CeoDecisionView,
    evaluate_ceo,
    evaluate_cost,
    evaluate_setup,
)
from data.pipelines.rfp_approval.checkpointer import open_checkpointer  # noqa: E402
from data.pipelines.rfp_approval.config import (  # noqa: E402
    ARBITRATION_ACTOR,
    CEO_NAME,
)
from data.pipelines.rfp_approval.coordinator import (  # noqa: E402
    run_coordinator,
    submit_ceo_decision,
)
from data.pipelines.rfp_approval.decisions import record_manual_annual_value  # noqa: E402
from data.pipelines.rfp_approval.facts import refresh_section_facts  # noqa: E402
from data.pipelines.rfp_approval.graph import (  # noqa: E402
    ApprovalGateError,
    compile_approval_graph,
    resume_approval,
    start_approval,
)
from data.pipelines.rfp_approval.models import (  # noqa: E402
    ApprovalDecision,
    ArbitrationRecord,
    FinalDocument,
)
from data.pipelines.rfp_approval.threads import (  # noqa: E402
    coordinator_thread_id,
    department_thread_id,
)
from data.pipelines.rfp_approval.trace import ticket_trace  # noqa: E402
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name or '(empty)'}")
    return url


def _apply(conn, paths) -> None:
    for path in paths:
        conn.exec_driver_sql(path.read_text(encoding="utf-8"))


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)
    clear_settings_cache()
    reset_engine()
    eng = create_engine(url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        _apply(conn, RFP_MIGRATIONS)
    yield eng
    reset_engine()
    eng.dispose()
    clear_settings_cache()


def _url() -> str:
    return os.environ["DATABASE_URL"]


def _documents(ticket_id) -> int:
    with session() as db:
        rows = list(
            db.exec(select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)).all()
        )
        return len(rows)


def _chat(text: str):
    def chat(**kwargs):
        return {"draft_markdown": text, "open_questions": []}

    return chat


def _seed(drafts: dict[str, str], *, budget: str | None = None):
    departments = list(drafts)
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/approval.pdf",
            synthesizer_payload={"departments_needed": departments},
        )
        ticket.set_part2_status("under_evaluation")
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                departments_needed=departments,
                budget_range=budget,
            )
        )
        for department_id, draft in drafts.items():
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    key_aspects=["offer validity"],
                    prompt_context="The client asked for a staffed counter.",
                    draft_content=draft,
                    evaluation_results={
                        "department_id": department_id,
                        "needs_human_review": True,
                        "iterations": 1,
                        "final": True,
                        "overall_pass": False,
                        "feedback_for_generator": "capped",
                    },
                )
            )
        db.commit()
        return ticket.ticket_id


def _budget(ticket_id, value: str | None) -> None:
    with session() as db:
        row = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).one()
        row.budget_range = value
        db.add(row)
        db.commit()


def _draft(ticket_id, department_id: str, text: str) -> None:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        row.draft_content = text
        db.add(row)
        db.commit()
    refresh_section_facts(ticket_id, department_id)


def _section(ticket_id, department_id: str) -> tuple:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        return (row.approval_status, row.approver, row.draft_content)


def _decisions(ticket_id) -> list[tuple]:
    with session() as db:
        rows = db.exec(
            select(ApprovalDecision)
            .where(ApprovalDecision.ticket_id == ticket_id)
            .order_by(ApprovalDecision.created_at, ApprovalDecision.decision_id)
        ).all()
        return [
            (
                row.department_id,
                row.decision,
                row.actor,
                row.comment,
                None if row.annual_value_usd is None else Decimal(row.annual_value_usd),
            )
            for row in rows
        ]


def _records(ticket_id) -> list[tuple]:
    with session() as db:
        rows = db.exec(
            select(ArbitrationRecord)
            .where(ArbitrationRecord.ticket_id == ticket_id)
            .order_by(ArbitrationRecord.created_at, ArbitrationRecord.record_id)
        ).all()
        return [
            (
                row.trigger_id,
                row.outcome,
                row.resolution,
                row.round,
                row.arbiter,
                row.actor,
                row.escalated_to,
                (row.evidence or {}).get("reason"),
            )
            for row in rows
        ]


def _ticket_status(ticket_id) -> str:
    with session() as db:
        return db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one().status


def _dept_snapshot(ticket_id, department_id: str):
    with open_checkpointer(_url()) as saver:
        graph = compile_approval_graph(saver, chat=None, max_change_rounds=2)
        return graph.get_state(
            {
                "configurable": {
                    "thread_id": department_thread_id(ticket_id, department_id),
                    "checkpoint_ns": "",
                }
            }
        )


def _fact(field: str, **overrides) -> dict:
    row = {
        "fact_id": str(uuid4()),
        "field": field,
        "status": "present",
        "currency": "USD",
        "unit_basis": "per_cover",
        "amount": Decimal("10"),
        "quantity": None,
        "span_text": "10",
        "span_start": 0,
        "span_end": 2,
        "draft_sha256": "abc",
    }
    row.update(overrides)
    return row


def test_cost_trigger_outcomes() -> None:
    fired = evaluate_cost(
        {
            "operaciones": [_fact("price_per_cover", amount=Decimal("40"))],
            "procurement": [_fact("ingredient_cost", amount=Decimal("45"))],
        }
    )
    assert fired.outcome == "fired"
    assert fired.arbiter == DEPARTMENTS["marketing"].owner
    assert fired.offending == ("operaciones", "procurement")
    clear = evaluate_cost(
        {
            "operaciones": [_fact("price_per_cover", amount=Decimal("40"))],
            "procurement": [_fact("ingredient_cost", amount=Decimal("12"))],
        }
    )
    assert clear.outcome == "not_fired"
    missing = evaluate_cost({"operaciones": [], "procurement": []})
    assert missing.outcome == "not_evaluable"
    mismatch = evaluate_cost(
        {
            "operaciones": [_fact("price_per_cover", currency="USD")],
            "procurement": [_fact("ingredient_cost", currency="COP")],
        }
    )
    assert mismatch.outcome == "not_evaluable"
    assert mismatch.reason == "unit basis or currency does not match"
    ambiguous = evaluate_cost(
        {
            "operaciones": [_fact("price_per_cover", status="ambiguous", amount=None)],
            "procurement": [_fact("ingredient_cost", amount=Decimal("12"))],
        }
    )
    assert ambiguous.outcome == "not_evaluable"
    assert ambiguous.reason == "ambiguous figure"


def test_setup_trigger_outcomes() -> None:
    fired = evaluate_setup(
        {"operaciones": [_fact("setup_lead_time", quantity=Decimal("6"), amount=None, unit_basis="days", currency=None)]}
    )
    assert fired.outcome == "fired"
    assert fired.arbiter == DEPARTMENTS["operaciones"].owner
    assert fired.escalated is False
    other = evaluate_setup(
        {
            "operaciones": [_fact("setup_lead_time", quantity=Decimal("6"), amount=None, unit_basis="days", currency=None)],
            "marketing": [_fact("setup_lead_time", quantity=Decimal("4"), amount=None, unit_basis="days", currency=None)],
        }
    )
    assert other.outcome == "fired"
    assert other.escalated is True
    assert other.escalated_to == DEPARTMENTS["marketing"].owner
    assert other.offending == ("marketing", "operaciones")
    held = evaluate_setup(
        {"operaciones": [_fact("setup_lead_time", quantity=Decimal("10"), amount=None, unit_basis="days", currency=None)]}
    )
    assert held.outcome == "not_fired"
    absent = evaluate_setup(
        {"operaciones": [_fact("setup_lead_time", status="absent", quantity=None, amount=None)]}
    )
    assert absent.outcome == "not_fired"
    ambiguous = evaluate_setup(
        {"procurement": [_fact("setup_lead_time", status="ambiguous", quantity=None, amount=None)]}
    )
    assert ambiguous.outcome == "not_evaluable"


def test_ceo_trigger_outcomes() -> None:
    pending = evaluate_ceo(
        amount_usd=Decimal("50000.01"),
        evaluable=True,
        above_threshold=True,
        ceo_decisions=[],
    )
    assert pending.outcome == "fired"
    assert pending.arbiter == CEO_NAME
    exact = evaluate_ceo(
        amount_usd=Decimal("50000.00"),
        evaluable=True,
        above_threshold=False,
        ceo_decisions=[],
    )
    assert exact.outcome == "not_fired"
    unknown = evaluate_ceo(
        amount_usd=None,
        evaluable=False,
        above_threshold=False,
        ceo_decisions=[],
    )
    assert unknown.outcome == "not_evaluable"
    assert unknown.reason == "annual_value_unknown"
    approved = evaluate_ceo(
        amount_usd=Decimal("80000.00"),
        evaluable=True,
        above_threshold=True,
        ceo_decisions=[
            CeoDecisionView("1", "approved", Decimal("80000.00")),
        ],
    )
    assert approved.outcome == "not_fired"
    stale = evaluate_ceo(
        amount_usd=Decimal("90000.00"),
        evaluable=True,
        above_threshold=True,
        ceo_decisions=[
            CeoDecisionView("1", "approved", Decimal("80000.00")),
        ],
    )
    assert stale.outcome == "fired"
    rejected = evaluate_ceo(
        amount_usd=Decimal("80000.00"),
        evaluable=True,
        above_threshold=True,
        ceo_decisions=[CeoDecisionView("1", "rejected", Decimal("80000.00"))],
    )
    assert rejected.outcome == "fired"
    assert rejected.reason == "ceo rejected"


def test_not_evaluable_is_stored_and_rerun_is_idempotent(engine) -> None:
    ticket_id = _seed({"marketing": "Original marketing draft."})
    first = start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert first[0].interrupted is True
    again = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    rows = _records(ticket_id)
    assert [row[1] for row in rows if row[0] == "cost-vs-feasibility"] == ["not_evaluable"]
    assert [row[1] for row in rows if row[0] == "setup-sla-breach"] == ["not_fired"]
    assert [row[1] for row in rows if row[0] == "ceo-threshold"] == ["not_evaluable"]
    assert again.ready is False
    assert "annual_value_unknown" in again.reasons
    assert again.interrupted is False
    third = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert len(_records(ticket_id)) == len(rows)
    assert third.reasons == again.reasons
    nodes = {row["node"] for row in ticket_trace(ticket_id) if row["department_id"] == "coordinator"}
    assert {"assess", "arbitrate", "ceo_gate", "readiness"} <= nodes


def test_forced_changes_on_an_interrupted_section(engine) -> None:
    ticket_id = _seed(
        {
            "operaciones": "The price is $40 USD per cover.",
            "procurement": "The ingredient cost estimate is $45 USD per cover.",
        }
    )
    start_approval(
        ticket_id,
        database_url=_url(),
        chat=_chat("The offer is valid for 30 days."),
    )
    for department_id in ("operaciones", "procurement"):
        status, approver, _draft_text = _section(ticket_id, department_id)
        assert status == "changes_requested"
        assert approver == ARBITRATION_ACTOR
        snap = _dept_snapshot(ticket_id, department_id)
        assert snap.interrupts
        assert int((snap.values or {}).get("change_rounds") or 0) == 0
    comments = [row[3] for row in _decisions(ticket_id) if row[2] == ARBITRATION_ACTOR]
    assert comments
    assert all("cost-vs-feasibility" in comment for comment in comments)
    assert all(DEPARTMENTS["marketing"].owner in comment for comment in comments)
    assert all(row[2] != DEPARTMENTS["operaciones"].owner for row in _decisions(ticket_id))
    fired = [row for row in _records(ticket_id) if row[0] == "cost-vs-feasibility" and row[1] == "fired"]
    assert fired
    assert fired[0][4] == DEPARTMENTS["marketing"].owner
    assert fired[0][5] == ARBITRATION_ACTOR


def test_forced_changes_reopen_an_approved_section(engine) -> None:
    ticket_id = _seed(
        {
            "operaciones": "Original operaciones draft.",
            "procurement": "Original procurement draft.",
        }
    )
    start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    for department_id in ("operaciones", "procurement"):
        resume_approval(
            ticket_id,
            department_id,
            "approve",
            DEPARTMENTS[department_id].owner,
            database_url=_url(),
            chat=_chat("unused"),
        )
    _draft(ticket_id, "operaciones", "The price is $40 USD per cover.")
    _draft(ticket_id, "procurement", "The ingredient cost estimate is $45 USD per cover.")
    result = run_coordinator(
        ticket_id,
        database_url=_url(),
        chat=_chat("The offer is valid for 30 days."),
    )
    assert result.ready is False
    for department_id in ("operaciones", "procurement"):
        status, approver, _draft_text = _section(ticket_id, department_id)
        assert status == "changes_requested"
        assert approver == ARBITRATION_ACTOR
        snap = _dept_snapshot(ticket_id, department_id)
        assert snap.interrupts
        assert int((snap.values or {}).get("change_rounds") or 0) == 0
        actors = [row[2] for row in _decisions(ticket_id) if row[0] == department_id]
        assert DEPARTMENTS[department_id].owner in actors
        assert ARBITRATION_ACTOR in actors


def test_rejected_section_is_not_reopened(engine) -> None:
    ticket_id = _seed(
        {
            "operaciones": "Original operaciones draft.",
            "procurement": "Original procurement draft.",
        }
    )
    start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    resume_approval(
        ticket_id,
        "procurement",
        "reject",
        DEPARTMENTS["procurement"].owner,
        comment="No.",
        database_url=_url(),
        chat=_chat("unused"),
    )
    resume_approval(
        ticket_id,
        "operaciones",
        "approve",
        DEPARTMENTS["operaciones"].owner,
        database_url=_url(),
        chat=_chat("unused"),
    )
    _draft(ticket_id, "operaciones", "The price is $40 USD per cover.")
    _draft(ticket_id, "procurement", "The ingredient cost estimate is $45 USD per cover.")
    result = run_coordinator(ticket_id, database_url=_url(), chat=_chat("should not run"))
    assert _section(ticket_id, "procurement")[0] == "rejected"
    assert _section(ticket_id, "operaciones")[0] == "approved"
    assert ARBITRATION_ACTOR not in [row[2] for row in _decisions(ticket_id)]
    blocked = [
        row for row in _records(ticket_id) if row[0] == "cost-vs-feasibility" and row[2] == "blocked_rejection"
    ]
    assert blocked
    assert "conflict_blocked_rejection:cost-vs-feasibility" in result.reasons
    assert result.ready is False


def test_setup_breach_escalates_to_camila_and_leaves_other_threads(engine) -> None:
    ticket_id = _seed(
        {
            "marketing": "Setup takes 6 business days.",
            "operaciones": "Setup takes 6 business days.",
            "training": "We will confirm the details with the client.",
        }
    )
    start_approval(
        ticket_id,
        database_url=_url(),
        chat=_chat("Setup takes 12 business days."),
    )
    training_before = _dept_snapshot(ticket_id, "training")
    run_coordinator(ticket_id, database_url=_url(), chat=_chat("Setup takes 12 business days."))
    training_after = _dept_snapshot(ticket_id, "training")
    assert training_before.config["configurable"]["checkpoint_id"] == (
        training_after.config["configurable"]["checkpoint_id"]
    )
    assert _section(ticket_id, "training")[0] is None
    fired = [
        row
        for row in _records(ticket_id)
        if row[0] == "setup-sla-breach" and row[1] == "fired"
    ]
    assert fired
    assert fired[0][4] == DEPARTMENTS["operaciones"].owner
    assert fired[0][6] == DEPARTMENTS["marketing"].owner
    for department_id in ("marketing", "operaciones"):
        assert _section(ticket_id, department_id)[1] == ARBITRATION_ACTOR


def test_arbitration_cap_marks_unresolved_without_using_owner_rounds(engine) -> None:
    calls = {"n": 0}

    def chat(**kwargs):
        calls["n"] += 1
        return {
            "draft_markdown": f"Setup takes 6 business days. Revision {calls['n']}.",
            "open_questions": [],
        }

    ticket_id = _seed({"operaciones": "Setup takes 6 business days."})
    start_approval(ticket_id, database_url=_url(), chat=chat)
    setup = [row for row in _records(ticket_id) if row[0] == "setup-sla-breach"]
    assert [row[2] for row in setup] == ["request_changes", "request_changes", "unresolved_escalated"]
    assert setup[-1][3] == 2
    assert calls["n"] > 0
    snap = _dept_snapshot(ticket_id, "operaciones")
    assert int((snap.values or {}).get("change_rounds") or 0) == 0
    stored = len(_records(ticket_id))
    used = calls["n"]
    run_coordinator(ticket_id, database_url=_url(), chat=chat)
    assert len(_records(ticket_id)) == stored
    assert calls["n"] == used
    result = run_coordinator(ticket_id, database_url=_url(), chat=chat)
    assert "conflict_unresolved_escalated:setup-sla-breach" in result.reasons
    assert result.ready is False
    assert _ticket_status(ticket_id) == "waiting_for_approval"


def test_ceo_gate_stays_open_while_another_department_approves(engine) -> None:
    ticket_id = _seed(
        {
            "marketing": "Original marketing draft.",
            "operaciones": "Original operaciones draft.",
        },
        budget="$80,000 USD",
    )
    started = start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert started
    operaciones = _dept_snapshot(ticket_id, "operaciones")
    first = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert first.interrupted is True
    assert first.ceo_payload["arbiter"] == CEO_NAME
    assert first.ceo_payload["annual_value_usd"] == "80000.00"
    assert "ceo_pending" in first.reasons
    assert first.thread_id == coordinator_thread_id(ticket_id)
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat("unused"),
    )
    after = _dept_snapshot(ticket_id, "operaciones")
    assert after.config["configurable"]["checkpoint_id"] == (
        operaciones.config["configurable"]["checkpoint_id"]
    )
    assert after.interrupts
    pending = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert pending.interrupted is True
    assert "ceo_pending" in pending.reasons
    assert _ticket_status(ticket_id) == "waiting_for_approval"
    with pytest.raises(ApprovalGateError):
        submit_ceo_decision(
            ticket_id,
            "approve",
            DEPARTMENTS["marketing"].owner,
            annual_value_usd=Decimal("80000.00"),
            database_url=_url(),
            chat=_chat("unused"),
        )
    assert run_coordinator(ticket_id, database_url=_url()).interrupted is True


def test_ceo_approve_and_ceo_reject(engine) -> None:
    approved_ticket = _seed({"marketing": "Original marketing draft."}, budget="$80,000 USD")
    start_approval(approved_ticket, database_url=_url(), chat=_chat("unused"))
    resume_approval(
        approved_ticket,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat("unused"),
    )
    approved = submit_ceo_decision(
        approved_ticket,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("80000"),
        comment="Approved for this value.",
        database_url=_url(),
        chat=_chat("unused"),
    )
    assert approved.ready is True
    assert approved.interrupted is False
    assert _ticket_status(approved_ticket) == "done"
    assert _documents(approved_ticket) == 1
    ceo_rows = [row for row in _decisions(approved_ticket) if row[0] is None]
    assert ceo_rows[-1][1:] == ("approved", CEO_NAME, "Approved for this value.", Decimal("80000.00"))

    rejected_ticket = _seed({"marketing": "Original marketing draft."}, budget="$80,000 USD")
    start_approval(rejected_ticket, database_url=_url(), chat=_chat("unused"))
    resume_approval(
        rejected_ticket,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat("unused"),
    )
    rejected = submit_ceo_decision(
        rejected_ticket,
        "reject",
        CEO_NAME,
        annual_value_usd=Decimal("80000.00"),
        comment="No.",
        database_url=_url(),
        chat=_chat("unused"),
    )
    assert rejected.ready is False
    assert rejected.interrupted is False
    assert "ceo_rejected" in rejected.reasons
    _budget(rejected_ticket, "$10,000 USD")
    still = run_coordinator(rejected_ticket, database_url=_url(), chat=_chat("unused"))
    assert still.interrupted is False
    assert "ceo_rejected" in still.reasons
    assert _ticket_status(rejected_ticket) == "waiting_for_approval"
    assert _documents(rejected_ticket) == 0


def test_unknown_annual_value_blocks_until_camila_records_one(engine) -> None:
    ticket_id = _seed({"marketing": "Original marketing draft."})
    start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat("unused"),
    )
    blocked = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert blocked.ready is False
    assert blocked.interrupted is False
    assert "annual_value_unknown" in blocked.reasons
    assert any(row[0] == "ceo-threshold" and row[1] == "not_evaluable" for row in _records(ticket_id))
    record_manual_annual_value(
        ticket_id,
        Decimal("10000"),
        database_url=_url(),
        chat=_chat("unused"),
    )
    cleared = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert cleared.ready is True
    assert cleared.interrupted is False
    assert "annual_value_unknown" not in cleared.reasons
    assert any(
        row[0] == "cost-vs-feasibility" and row[1] == "not_evaluable" for row in _records(ticket_id)
    )


def test_changed_annual_value_reopens_the_ceo_gate(engine) -> None:
    ticket_id = _seed({"marketing": "Original marketing draft."}, budget="$80,000 USD")
    start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    submit_ceo_decision(
        ticket_id,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("80000.00"),
        database_url=_url(),
        chat=_chat("unused"),
    )
    assert _ticket_status(ticket_id) == "waiting_for_approval"
    assert _documents(ticket_id) == 0
    _budget(ticket_id, "$90,000 USD")
    reopened = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert reopened.ready is False
    assert reopened.interrupted is True
    assert reopened.ceo_payload["annual_value_usd"] == "90000.00"
    assert "ceo_pending" in reopened.reasons
    with pytest.raises(ApprovalGateError):
        submit_ceo_decision(
            ticket_id,
            "approve",
            CEO_NAME,
            annual_value_usd=Decimal("80000.00"),
            database_url=_url(),
            chat=_chat("unused"),
        )
    assert run_coordinator(ticket_id, database_url=_url()).interrupted is True
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat("unused"),
    )
    assert _ticket_status(ticket_id) == "waiting_for_approval"
    cleared = submit_ceo_decision(
        ticket_id,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("90000.00"),
        database_url=_url(),
        chat=_chat("unused"),
    )
    assert cleared.ready is True
    assert _ticket_status(ticket_id) == "done"
    assert _documents(ticket_id) == 1
    amounts = [row[4] for row in _decisions(ticket_id) if row[0] is None and row[1] == "approved"]
    assert amounts == [Decimal("80000.00"), Decimal("90000.00")]


def test_coordinator_survives_restart_on_its_own_thread(engine) -> None:
    ticket_id = _seed(
        {
            "marketing": "Original marketing draft.",
            "operaciones": "Original operaciones draft.",
        },
        budget="$80,000 USD",
    )
    start_approval(ticket_id, database_url=_url(), chat=_chat("unused"))
    script = f"""
import os
import sys
sys.path.insert(0, os.environ["RFP_REPO_ROOT"])
sys.path.insert(0, os.path.join(os.environ["RFP_REPO_ROOT"], "services", "api"))
from data.pipelines.rfp_approval.coordinator import run_coordinator
result = run_coordinator("{ticket_id}", database_url=os.environ["DATABASE_URL"])
print(result.thread_id)
print(result.interrupted)
print(result.ready)
print("ceo_pending" in result.reasons)
"""
    env = os.environ.copy()
    env["RFP_REPO_ROOT"] = str(_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert completed.returncode == 0, completed.stderr
    thread_id, interrupted, ready, pending = completed.stdout.splitlines()
    assert thread_id == f"rfp-{ticket_id}:coordinator"
    assert interrupted == "True"
    assert ready == "False"
    assert pending == "True"
    live = run_coordinator(ticket_id, database_url=_url(), chat=_chat("unused"))
    assert live.interrupted is True
    assert live.thread_id != department_thread_id(ticket_id, "marketing")
    marketing = _dept_snapshot(ticket_id, "marketing")
    operaciones = _dept_snapshot(ticket_id, "operaciones")
    assert marketing.interrupts and operaciones.interrupts


def test_arbitration_node_makes_no_model_call(engine, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def boom(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("model call")

    monkeypatch.setattr("data.pipelines.rfp_intake.llm.chat_json", boom)
    monkeypatch.setattr("data.pipelines.rfp_response.generators.plumbing.chat_json", boom)
    monkeypatch.setattr("data.pipelines.rfp_response.evaluators.guidelines.chat_json", boom)
    monkeypatch.setattr("data.pipelines.rfp_response.evaluators.relevance.chat_json", boom)
    evaluate_cost({"operaciones": [_fact("price_per_cover", amount=Decimal("40"))], "procurement": []})
    evaluate_setup({})
    evaluate_ceo(amount_usd=None, evaluable=False, above_threshold=False, ceo_decisions=[])
    ticket_id = _seed(
        {
            "operaciones": "The price is $40 USD per cover.",
            "procurement": "The ingredient cost estimate is $45 USD per cover.",
        }
    )
    start_approval(
        ticket_id,
        database_url=_url(),
        chat=_chat("The offer is valid for 30 days."),
    )
    assert calls["n"] == 0
    assert any(row[5] == ARBITRATION_ACTOR for row in _records(ticket_id))
