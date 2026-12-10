"""Idempotent decisions, serialized starts, checkpoint guard, trace, and facts.

Postgres cases use ``RFP_INTAKE_TEST_DATABASE_URL``. Extraction tests do not
call a model. Seed-request drafts are not stored in this database, so the
coverage cases are fixtures.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlmodel import select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_approval import graph as graph_mod  # noqa: E402
from data.pipelines.rfp_approval.checkpointer import (  # noqa: E402
    CHECKPOINT_POSTGRES_VERSION,
    CheckpointSchemaError,
    assert_checkpoint_sql_is_qualified,
    open_checkpointer,
    qualify_checkpoint_sql,
)
from data.pipelines.rfp_approval.facts import (  # noqa: E402
    current_section_facts,
    extract_section_facts,
    refresh_section_facts,
)
from data.pipelines.rfp_approval.graph import (  # noqa: E402
    compile_approval_graph,
    resume_approval,
    start_approval,
)
from data.pipelines.rfp_approval.models import ApprovalDecision  # noqa: E402
from data.pipelines.rfp_approval.threads import department_thread_id  # noqa: E402
from data.pipelines.rfp_approval.trace import (  # noqa: E402
    append_trace,
    resume_trace_key,
    ticket_trace,
)
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)
from data.pipelines.rfp_intake.schema_compare import compare_schema  # noqa: E402

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_PART2_SAFE = (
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


def _seed(*departments: str, status: str = "under_evaluation"):
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/approval.pdf",
            synthesizer_payload={"departments_needed": list(departments)},
        )
        ticket.set_part2_status(status)
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                departments_needed=list(departments),
            )
        )
        for department_id in departments:
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    key_aspects=["offer validity"],
                    prompt_context="The client asked for a staffed counter.",
                    draft_content=f"Original {department_id} draft.",
                    evaluation_results={
                        "department_id": department_id,
                        "needs_human_review": True,
                        "iterations": 3,
                        "final": True,
                    },
                )
            )
        db.commit()
        return ticket.ticket_id


def _chat():
    def chat(**_kwargs):
        return {
            "draft_markdown": (
                "Revised department section. consistent quality, warm experience, "
                "and speed of service. The offer is valid for 30 days from issuance. "
                "Setup will take 12 business days. The price is $40 USD per cover "
                "and COP 160000 per cover."
            ),
            "open_questions": [],
        }

    return chat


def _decisions(ticket_id) -> list[tuple]:
    with session() as db:
        rows = db.exec(
            select(ApprovalDecision)
            .where(ApprovalDecision.ticket_id == ticket_id)
            .order_by(ApprovalDecision.created_at, ApprovalDecision.decision_id)
        ).all()
        return [(row.decision, row.actor, row.idempotency_key) for row in rows]


def _present(facts: list[dict], field: str, currency: str | None = None) -> dict | None:
    for row in facts:
        if row["field"] == field and row["status"] == "present" and row["currency"] == currency:
            return row
    return None


def test_checkpoint_package_is_pinned_and_unqualified_sql_is_refused() -> None:
    assert version("langgraph-checkpoint-postgres") == "3.2.1"
    assert version("langgraph-checkpoint-postgres") == CHECKPOINT_POSTGRES_VERSION
    pyproject = (_ROOT / "services" / "api" / "pyproject.toml").read_text(encoding="utf-8")
    assert 'langgraph-checkpoint-postgres==3.2.1' in pyproject
    with pytest.raises(CheckpointSchemaError, match="unqualified checkpoint table"):
        assert_checkpoint_sql_is_qualified(
            "INSERT INTO checkpoints (thread_id) VALUES ('x')"
        )
    qualified = qualify_checkpoint_sql("INSERT INTO checkpoints (thread_id) VALUES ('x')")
    assert_checkpoint_sql_is_qualified(qualified)


def test_guard_stops_unqualified_sql_before_it_reaches_public(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = _database_url()
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.exec_driver_sql("drop table if exists public.checkpoints")
        conn.exec_driver_sql("create table public.checkpoints (thread_id text)")
        conn.exec_driver_sql("insert into public.checkpoints values ('decoy')")

    def _identity(statement: str, schema: str = "rfp_checkpoint") -> str:
        return statement

    monkeypatch.setattr(
        "data.pipelines.rfp_approval.checkpointer.qualify_checkpoint_sql",
        _identity,
    )
    with pytest.raises(CheckpointSchemaError, match="unqualified"):
        with open_checkpointer(url):
            pass
    with eng.connect() as conn:
        decoys = conn.exec_driver_sql(
            "select count(*) from public.checkpoints where thread_id = 'decoy'"
        ).scalar()
        leaked = conn.exec_driver_sql(
            "select count(*) from public.checkpoints where thread_id <> 'decoy'"
        ).scalar()
    assert decoys == 1
    assert leaked == 0
    with eng.begin() as conn:
        conn.exec_driver_sql("drop table if exists public.checkpoints")
    eng.dispose()


def test_decision_replay_after_commit_keeps_one_row(engine, monkeypatch) -> None:
    ticket_id = _seed("marketing")
    url = _url()
    start_approval(ticket_id, database_url=url, chat=_chat())
    owner = DEPARTMENTS["marketing"].owner
    real = graph_mod.record_department_decision
    calls = {"n": 0}

    def _crash_after_commit(*args, **kwargs):
        calls["n"] += 1
        row = real(*args, **kwargs)
        if calls["n"] == 1:
            raise RuntimeError("crash before checkpoint")
        return row

    monkeypatch.setattr(graph_mod, "record_department_decision", _crash_after_commit)
    with pytest.raises(RuntimeError, match="crash before checkpoint"):
        resume_approval(
            ticket_id, "marketing", "approve", owner, comment="Ship it", database_url=url
        )
    assert len(_decisions(ticket_id)) == 1
    assert _decisions(ticket_id)[0][0] == "approved"

    monkeypatch.setattr(graph_mod, "record_department_decision", real)
    config = {
        "configurable": {
            "thread_id": department_thread_id(ticket_id, "marketing"),
            "checkpoint_ns": "",
        }
    }
    with open_checkpointer(url) as saver:
        compiled = compile_approval_graph(saver, chat=_chat(), max_change_rounds=2)
        compiled.invoke(None, config, durability="sync")
        snapshot = compiled.get_state(config)
    assert len(_decisions(ticket_id)) == 1
    assert snapshot.values["phase"] == "approved"
    assert snapshot.interrupts == ()
    assert snapshot.values["decision_key"] == _decisions(ticket_id)[0][2]


def test_overlapping_starts_for_one_ticket_do_not_duplicate(engine) -> None:
    ticket_id = _seed("marketing", "operaciones")
    seen: list[str] = []
    release = threading.Event()
    marketing_inside = threading.Event()
    results: list = []
    errors: list[BaseException] = []

    def _enter(department_id: str) -> None:
        seen.append(department_id)
        if department_id == "marketing":
            marketing_inside.set()
            release.wait(timeout=5)

    def _run() -> None:
        try:
            results.append(
                start_approval(
                    ticket_id,
                    database_url=_url(),
                    chat=_chat(),
                    on_department_enter=_enter,
                )
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    first = threading.Thread(target=_run)
    second = threading.Thread(target=_run)
    first.start()
    assert marketing_inside.wait(timeout=5)
    time.sleep(0.3)
    second.start()
    time.sleep(0.4)
    assert seen.count("marketing") == 1
    release.set()
    first.join(timeout=20)
    second.join(timeout=20)
    assert errors == []
    assert seen.count("marketing") == 1
    assert seen.count("operaciones") == 1
    assert len(results) == 2
    assert [item.checkpoint_id for item in results[0]] == [
        item.checkpoint_id for item in results[1]
    ]
    assert _decisions(ticket_id) == []


def test_starts_for_different_tickets_do_not_block_each_other(engine) -> None:
    first_id = _seed("marketing")
    second_id = _seed("operaciones")
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def _enter(_department_id: str) -> None:
        barrier.wait(timeout=5)

    def _run(ticket_id) -> None:
        try:
            start_approval(
                ticket_id,
                database_url=_url(),
                chat=_chat(),
                on_department_enter=_enter,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=_run, args=(first_id,)),
        threading.Thread(target=_run, args=(second_id,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == []


def test_resume_trace_keeps_same_verb_with_different_comments(engine) -> None:
    ticket_id = _seed("marketing")
    draft_hash = "abc123"
    first = resume_trace_key(
        str(ticket_id), "marketing", 0, draft_hash, "approve", "Ship it"
    )
    second = resume_trace_key(
        str(ticket_id), "marketing", 0, draft_hash, "approve", "Ship the revised price"
    )
    assert first != second
    when = datetime.now(timezone.utc)
    for key, comment in ((first, "Ship it"), (second, "Ship the revised price")):
        append_trace(
            ticket_id=ticket_id,
            department_id="marketing",
            thread_id=department_thread_id(ticket_id, "marketing"),
            node="present",
            actor="Camila Ospina",
            status="completed",
            started_at=when,
            finished_at=when,
            input_summary={"change_rounds": 0},
            output_summary={"decision": "approve", "comment": comment},
            idempotency_key=key,
        )
    rows = [row for row in ticket_trace(ticket_id) if row["node"] == "present"]
    assert [row["output_summary"]["comment"] for row in rows] == [
        "Ship it",
        "Ship the revised price",
    ]
    assert append_trace(
        ticket_id=ticket_id,
        department_id="marketing",
        thread_id=department_thread_id(ticket_id, "marketing"),
        node="present",
        actor="Camila Ospina",
        status="completed",
        started_at=when,
        finished_at=when,
        input_summary={},
        output_summary={"decision": "approve", "comment": "Ship it"},
        idempotency_key=first,
    )["trace_id"] == rows[0]["trace_id"]


def test_trace_covers_a_change_request_and_an_approval(engine) -> None:
    ticket_id = _seed("marketing")
    url = _url()
    owner = DEPARTMENTS["marketing"].owner
    start_approval(ticket_id, database_url=url, chat=_chat(), max_change_rounds=2)
    resume_approval(
        ticket_id,
        "marketing",
        "request_changes",
        owner,
        comment="Name the offer window.",
        database_url=url,
        chat=_chat(),
        max_change_rounds=2,
    )
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        owner,
        comment="Accept the revision",
        database_url=url,
        chat=_chat(),
        max_change_rounds=2,
    )
    traced = ticket_trace(ticket_id)
    assert any(row["department_id"] == "coordinator" for row in traced)
    rows = [row for row in traced if row["department_id"] == "marketing"]
    assert [(row["node"], row["status"]) for row in rows] == [
        ("present", "interrupted"),
        ("present", "completed"),
        ("apply_decision", "completed"),
        ("regenerate", "completed"),
        ("present", "interrupted"),
        ("present", "completed"),
        ("apply_decision", "completed"),
    ]
    assert rows[1]["actor"] == owner
    assert rows[1]["output_summary"]["decision"] == "request_changes"
    assert rows[1]["output_summary"]["comment"] == "Name the offer window."
    assert rows[-1]["input_summary"]["comment"] == "Accept the revision"
    assert rows[2]["output_summary"]["stored_decision"] == "changes_requested"
    assert rows[3]["actor"] == "approval-graph"
    assert rows[3]["output_summary"]["regenerated"] is True
    assert rows[-1]["output_summary"]["stored_decision"] == "approved"
    blob = str(rows)
    assert "Original marketing draft." not in blob
    assert "Revised department section." not in blob
    assert rows[0]["input_summary"]["draft_sha256"]
    assert rows[0]["input_summary"]["draft_length"] > 0
    with session() as db:
        state_rows = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
        assert state_rows.draft_content.startswith("Revised department section.")
    config = {
        "configurable": {
            "thread_id": department_thread_id(ticket_id, "marketing"),
            "checkpoint_ns": "",
        }
    }
    with open_checkpointer(url) as saver:
        compiled = compile_approval_graph(saver, chat=_chat(), max_change_rounds=2)
        snapshot = compiled.get_state(config)
    state_traces = snapshot.values["traces"]
    assert [(row["node"], row["status"]) for row in state_traces] == [
        (row["node"], row["status"]) for row in rows
    ]
    assert "Original marketing draft." not in str(state_traces)
    assert "Revised department section." not in str(state_traces)


def test_fact_coverage_on_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)
    cases = {
        "part2_safe_fixture": _PART2_SAFE,
        "cost_vs_price_operations": (
            "The price is $45 USD per cover and COP 180000 per cover."
        ),
        "cost_vs_price_procurement": (
            "The ingredient cost estimate is $12 USD per cover and COP 48000 per cover."
        ),
        "setup_under_ten": "Setup takes 6 business days.",
        "no_figures": "We will confirm the details with the client.",
        "cop_only": "The price is COP 90000 per event.",
        "usd_only": "The price is $80 USD per cover.",
        "open_setup_wording": "Setup will be done within a week.",
        "live_budget_range": (
            "The stated budget range is **$60,000–$75,000 USD**, equivalent to "
            "**COP 240,000,000–300,000,000** as a reference conversion at "
            "**4,000 COP per USD**; this conversion is not an RFP figure."
        ),
        "live_markdown_validity": "The offer is valid for **30 days from issuance**.",
        "live_validity_heading": (
            "### Offer validity\nThis offer is valid for **30 days from issuance**."
        ),
        "bare_dollar_sign": "The price is $45 per cover.",
        "live_usd_range_without_second_symbol": (
            "The handoff lists a budget range of **USD 60,000–75,000**."
        ),
        "per_cover_range": "The price is $45–$50 USD per cover.",
    }
    coverage = {
        name: extract_section_facts(text, handoff="", fx_rate=None) for name, text in cases.items()
    }
    safe = coverage["part2_safe_fixture"]
    assert _present(safe, "offer_validity")["quantity"] == Decimal("30")
    assert _present(safe, "setup_lead_time")["quantity"] == Decimal("10")
    assert _present(safe, "price_per_cover", "USD") is None
    operations = coverage["cost_vs_price_operations"]
    assert _present(operations, "price_per_cover", "USD")["amount"] == Decimal("45")
    assert _present(operations, "price_per_cover", "COP")["amount"] == Decimal("180000")
    assert "45" in _present(operations, "price_per_cover", "USD")["span_text"]
    procurement = coverage["cost_vs_price_procurement"]
    assert _present(procurement, "ingredient_cost", "USD")["amount"] == Decimal("12")
    assert _present(procurement, "ingredient_cost", "USD")["unit_basis"] == "per_cover"
    assert _present(procurement, "ingredient_cost", "COP")["amount"] == Decimal("48000")
    under = coverage["setup_under_ten"]
    assert _present(under, "setup_lead_time")["quantity"] == Decimal("6")
    assert _present(under, "setup_lead_time")["span_text"] == "6 business days"
    none = coverage["no_figures"]
    assert none
    assert all(row["status"] == "absent" for row in none)
    assert _present(none, "setup_lead_time") is None
    assert _present(none, "offer_validity") is None
    cop_only = coverage["cop_only"]
    assert _present(cop_only, "price_per_event", "COP")["amount"] == Decimal("90000")
    assert _present(cop_only, "price_per_event", "USD") is None
    usd_only = coverage["usd_only"]
    assert _present(usd_only, "price_per_cover", "USD")["amount"] == Decimal("80")
    assert _present(usd_only, "price_per_cover", "COP") is None
    opened = coverage["open_setup_wording"]
    assert _present(opened, "setup_lead_time") is None
    absent_setup = next(
        row for row in opened if row["field"] == "setup_lead_time" and row["status"] == "absent"
    )
    assert absent_setup["absent_reason"] == "not_stated"
    budget = coverage["live_budget_range"]
    for field in ("price_per_cover", "price_per_event"):
        row = next(item for item in budget if item["field"] == field and item["currency"] == "USD")
        assert row["status"] == "absent"
        assert row["absent_reason"] == "not_stated"
        assert row["amount"] is None
        assert row["span_text"] is None
    assert all("60,000" not in (row["span_text"] or "") for row in budget)
    assert all("75,000" not in (row["span_text"] or "") for row in budget)
    assert all(
        row["amount"] not in {Decimal("4000"), Decimal("240000000"), Decimal("300000000")}
        for row in budget
    )
    assert _present(budget, "ingredient_cost") is None
    validity = _present(coverage["live_markdown_validity"], "offer_validity")
    assert validity["quantity"] == Decimal("30")
    assert validity["span_text"] == "valid for **30 days"
    heading = _present(coverage["live_validity_heading"], "offer_validity")
    assert heading["quantity"] == Decimal("30")
    assert heading["span_text"] == "valid for **30 days"
    bare = next(
        row
        for row in coverage["bare_dollar_sign"]
        if row["field"] == "price_per_cover" and row["status"] == "ambiguous"
    )
    assert bare["absent_reason"] == "unclear_currency"
    assert bare["amount"] is None
    assert bare["currency"] is None
    assert "$45" in bare["span_text"]
    usd_range = next(
        row
        for row in coverage["live_usd_range_without_second_symbol"]
        if row["field"] == "price_per_event" and row["currency"] == "USD"
    )
    assert usd_range["status"] == "absent"
    assert usd_range["absent_reason"] == "not_stated"
    assert usd_range["amount"] is None
    assert usd_range["span_text"] is None
    priced = next(
        row
        for row in coverage["per_cover_range"]
        if row["field"] == "price_per_cover" and row["status"] == "ambiguous"
    )
    assert priced["absent_reason"] == "conflicting_values"
    assert priced["amount"] is None
    assert "45" in priced["span_text"] and "50" in priced["span_text"]
    for rows in coverage.values():
        assert {row["extractor"] for row in rows} == {"deterministic"}


def test_current_facts_follow_the_stored_draft_only(engine) -> None:
    ticket_id = _seed("operaciones")
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
        row.draft_content = "The price is $45 USD per cover and COP 180000 per cover."
        db.add(row)
        db.commit()
    first = refresh_section_facts(ticket_id, "operaciones")
    again = refresh_section_facts(ticket_id, "operaciones")
    assert len(again) == len(first)
    assert _present(current_section_facts(ticket_id, "operaciones"), "price_per_cover", "USD")[
        "amount"
    ] == Decimal("45")
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
        row.draft_content = "We will confirm the details with the client."
        db.add(row)
        db.commit()
    assert current_section_facts(ticket_id, "operaciones") == []
    refreshed = refresh_section_facts(ticket_id, "operaciones")
    assert refreshed
    assert _present(refreshed, "price_per_cover", "USD") is None
    assert all(row["status"] == "absent" or row["field"] != "price_per_cover" for row in refreshed)
    assert refreshed[0]["draft_sha256"] != first[0]["draft_sha256"]


def test_migration_preserves_existing_decision_rows() -> None:
    url = _database_url()
    ticket_id = uuid4()
    decision_id = uuid4()
    fact_id = uuid4()
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        _apply(conn, RFP_MIGRATIONS[:-1])
        conn.exec_driver_sql(
            """
            insert into rfp_intake.tickets
                (ticket_id, rfp_id, status, raw_pdf_path, created_at, updated_at)
            values
                (%(ticket_id)s, %(ticket_id)s, 'under_evaluation', 'data/raw/rfp/x.pdf', now(), now())
            """,
            {"ticket_id": ticket_id},
        )
        conn.exec_driver_sql(
            """
            insert into rfp_intake.approval_decisions
                (decision_id, ticket_id, department_id, decision, actor, comment, created_at)
            values
                (%(decision_id)s, %(ticket_id)s, 'marketing', 'approved',
                 'Camila Ospina', 'kept', now())
            """,
            {"decision_id": decision_id, "ticket_id": ticket_id},
        )
        conn.exec_driver_sql(
            """
            insert into rfp_intake.section_facts (
                fact_id, ticket_id, department_id, draft_sha256, fact_key,
                field, status, absent_reason, extractor, created_at
            ) values (
                %(fact_id)s, %(ticket_id)s, 'marketing', 'abc',
                'offer_validity:-:absent', 'offer_validity', 'absent',
                'not_stated', 'deterministic', now()
            )
            """,
            {"fact_id": fact_id, "ticket_id": ticket_id},
        )
    with eng.begin() as conn:
        _apply(conn, RFP_MIGRATIONS[-1:])
    with eng.connect() as conn:
        row = conn.exec_driver_sql(
            """
            select decision, actor, comment, idempotency_key
            from rfp_intake.approval_decisions
            where decision_id = %(decision_id)s
            """,
            {"decision_id": decision_id},
        ).one()
        count = conn.exec_driver_sql(
            "select count(*) from rfp_intake.approval_decisions"
        ).scalar()
        traces = conn.exec_driver_sql(
            "select count(*) from rfp_intake.approval_traces"
        ).scalar()
        fact = conn.exec_driver_sql(
            """
            select status, absent_reason
            from rfp_intake.section_facts
            where fact_id = %(fact_id)s
            """,
            {"fact_id": fact_id},
        ).one()
        facts = conn.exec_driver_sql(
            "select count(*) from rfp_intake.section_facts"
        ).scalar()
    assert row == ("approved", "Camila Ospina", "kept", None)
    assert count == 1
    assert traces == 0
    assert fact == ("absent", "not_stated")
    assert facts == 1
    eng.dispose()


def test_schema_matches_models(engine) -> None:
    assert compare_schema(engine) == []
