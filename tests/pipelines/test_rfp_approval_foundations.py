"""Part 3 approval foundations: config, threads, value, status, persistence.

Postgres cases use ``RFP_INTAKE_TEST_DATABASE_URL`` (name contains ``test``,
never the shared ``brasaland`` database).
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlmodel import Session, select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from app.routers.rfp import _ticket_detail  # noqa: E402
from data.pipelines.rfp_approval.config import (  # noqa: E402
    ANNUAL_CONTRACT_THRESHOLD_USD,
    ARBITRATION_TRIGGERS,
    CEO_NAME,
    TRIGGER_IDS,
)
from data.pipelines.rfp_approval.decisions import (  # noqa: E402
    estimate_ticket_annual_value,
    record_department_decision,
    record_manual_annual_value,
)
from data.pipelines.rfp_approval.models import (  # noqa: E402
    ApprovalDecision,
    FinalDocument,
)
from data.pipelines.rfp_approval.threads import (  # noqa: E402
    coordinator_thread_id,
    department_thread_id,
)
from data.pipelines.rfp_approval.value import (  # noqa: E402
    ManualAnnualValue,
    estimate_annual_value,
)
from data.pipelines.rfp_intake.constants import (  # noqa: E402
    DEPARTMENT_IDS,
    DEPARTMENTS,
    DomainConstraintError,
)
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_SEEDS = _ROOT / "rfp-requests" / "brasaland"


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


def test_trigger_config_uses_briefing_owners() -> None:
    assert TRIGGER_IDS == frozenset(
        {"cost-vs-feasibility", "setup-sla-breach", "ceo-threshold"}
    )
    assert ARBITRATION_TRIGGERS["cost-vs-feasibility"].arbiter == DEPARTMENTS["marketing"].owner
    assert ARBITRATION_TRIGGERS["setup-sla-breach"].arbiter == DEPARTMENTS["operaciones"].owner
    assert (
        ARBITRATION_TRIGGERS["setup-sla-breach"].escalation_arbiter
        == DEPARTMENTS["marketing"].owner
    )
    assert ARBITRATION_TRIGGERS["ceo-threshold"].arbiter == CEO_NAME
    assert CEO_NAME == "Mariana Restrepo"
    assert ANNUAL_CONTRACT_THRESHOLD_USD == Decimal("50000")


def test_thread_ids_are_unique_per_ticket_and_department() -> None:
    first, second = uuid4(), uuid4()
    ids = [coordinator_thread_id(first), coordinator_thread_id(second)]
    for ticket_id in (first, second):
        for department_id in DEPARTMENT_IDS:
            ids.append(department_thread_id(ticket_id, department_id))
    assert len(ids) == len(set(ids))
    assert department_thread_id(first, "marketing") == f"rfp-{first}:marketing"
    assert coordinator_thread_id(first) == f"rfp-{first}:coordinator"
    assert department_thread_id(str(first), "procurement") == department_thread_id(
        first, "procurement"
    )
    with pytest.raises(DomainConstraintError):
        department_thread_id(first, "coordinator")
    with pytest.raises(ValueError):
        coordinator_thread_id("not-a-uuid")


def test_part3_status_transitions_and_detail_timestamps() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    with pytest.raises(DomainConstraintError, match="cannot set status"):
        ticket.set_part3_status("waiting_for_approval")
    with pytest.raises(DomainConstraintError, match="Part 3 cannot set"):
        ticket.set_part3_status("drafting")
    ticket.set_part2_status("under_evaluation")
    with pytest.raises(DomainConstraintError, match="cannot set status 'done'"):
        ticket.set_part3_status("done")
    entered = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    ticket.set_part3_status("waiting_for_approval", at=entered)
    assert ticket.status == "waiting_for_approval"
    assert ticket.waiting_for_approval_at == entered
    assert ticket.done_at is None
    finished = entered + timedelta(hours=1)
    ticket.set_part3_status("done", at=finished)
    assert ticket.status == "done"
    assert ticket.done_at == finished
    assert ticket.waiting_for_approval_at == entered
    with pytest.raises(DomainConstraintError):
        ticket.set_part3_status("waiting_for_approval")

    review = Ticket.create(raw_pdf_path="data/raw/rfp/y.pdf")
    review.set_part2_status("needs_human_review")
    review.set_part3_status("waiting_for_approval", at=entered)
    detail = _ticket_detail(review, None, [])
    assert detail.waiting_for_approval_at == entered
    assert detail.done_at is None


def test_estimator_parses_ranges_points_unknown_and_manual() -> None:
    ranged = estimate_annual_value("$60–75k USD/year")
    assert ranged.source == "budget_range"
    assert ranged.basis == "midpoint"
    assert ranged.low_usd == Decimal("60000.00")
    assert ranged.high_usd == Decimal("75000.00")
    assert ranged.amount_usd == Decimal("67500.00")
    assert ranged.threshold == "above_threshold"

    labeled = estimate_annual_value("Estimated annual contract value: $60,000 – $75,000 USD")
    assert labeled.amount_usd == Decimal("67500.00")
    assert labeled.basis == "midpoint"

    point = estimate_annual_value("$50,000 USD/year")
    assert point.basis == "point"
    assert point.amount_usd == Decimal("50000.00")
    assert point.threshold == "not_above_threshold"

    above = estimate_annual_value("$50,000.01 USD")
    assert above.threshold == "above_threshold"

    monthly = estimate_annual_value("$4,000 USD per month")
    assert monthly.basis == "point_monthly_x12"
    assert monthly.amount_usd == Decimal("48000.00")
    assert monthly.threshold == "not_above_threshold"

    for text in (None, "", "TBD", "120.000.000 COP", "$10,000 and $20,000"):
        unknown = estimate_annual_value(text)
        assert unknown.source == "unknown"
        assert unknown.amount_usd is None
        assert unknown.threshold == "not_yet_evaluable"
        assert unknown.evaluable is False

    manual = estimate_annual_value(
        None,
        manual=ManualAnnualValue(amount_usd=Decimal("12000"), actor="Camila Ospina"),
    )
    assert manual.source == "manual"
    assert manual.basis == "manual"
    assert manual.amount_usd == Decimal("12000.00")
    assert manual.actor == "Camila Ospina"
    assert manual.threshold == "not_above_threshold"

    ignored = estimate_annual_value(
        "$10,000 USD/year",
        manual=ManualAnnualValue(amount_usd=Decimal("90000"), actor="Camila Ospina"),
    )
    assert ignored.source == "budget_range"
    assert ignored.amount_usd == Decimal("10000.00")

    wrong_actor = estimate_annual_value(
        None,
        manual=ManualAnnualValue(amount_usd=Decimal("90000"), actor="Felipe Guerrero"),
    )
    assert wrong_actor.source == "unknown"
    assert wrong_actor.threshold == "not_yet_evaluable"


def test_seed_pdf_budget_text() -> None:
    from markitdown import MarkItDown

    from data.pipelines.rfp_intake.metadata import extract_metadata_deterministic

    converter = MarkItDown()
    markdown = {
        path.name: converter.convert(str(path)).text_content or ""
        for path in sorted(_SEEDS.glob("brasaland-request-*.pdf"))
    }
    formal = extract_metadata_deterministic(markdown["brasaland-request-1.pdf"])
    informal = extract_metadata_deterministic(markdown["brasaland-request-2.pdf"])
    invalid = extract_metadata_deterministic(markdown["brasaland-request-3.pdf"])

    formal_estimate = estimate_annual_value(formal.budget_range)
    assert formal.budget_range is not None
    assert "$60" in formal.budget_range
    assert formal_estimate.source == "budget_range"
    assert formal_estimate.basis == "midpoint"
    assert formal_estimate.amount_usd == Decimal("67500.00")
    assert formal_estimate.threshold == "above_threshold"

    assert informal.budget_range is None
    informal_estimate = estimate_annual_value(informal.budget_range)
    assert informal_estimate.source == "unknown"
    assert informal_estimate.threshold == "not_yet_evaluable"

    assert invalid.budget_range is None
    invalid_estimate = estimate_annual_value(invalid.budget_range)
    assert invalid_estimate.source == "unknown"
    assert invalid_estimate.threshold == "not_yet_evaluable"


def _checkpoint(marker: str) -> dict:
    return {
        "v": 4,
        "ts": "2026-12-10T15:00:00.000000+00:00",
        "id": str(uuid4()),
        "channel_values": {"marker": marker},
        "channel_versions": {"marker": 1},
        "versions_seen": {"__input__": {}},
    }


def test_checkpoint_survives_restart_and_isolates_threads() -> None:
    from data.pipelines.rfp_approval.checkpointer import CHECKPOINT_SCHEMA, open_checkpointer

    url = _database_url()
    first = uuid4()
    second = uuid4()
    department = department_thread_id(first, "marketing")
    coordinator = coordinator_thread_id(first)
    other = coordinator_thread_id(second)
    with create_engine(url).begin() as conn:
        for table in (
            "checkpoint_writes",
            "checkpoint_blobs",
            "checkpoint_migrations",
            "checkpoints",
        ):
            conn.exec_driver_sql(f"drop table if exists public.{table}")
        conn.exec_driver_sql(f"drop schema if exists {CHECKPOINT_SCHEMA} cascade")

    def _put(thread_id: str, marker: str) -> None:
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        with open_checkpointer(url) as saver:
            saver.put(config, _checkpoint(marker), {}, {})

    _put(department, "marketing-a")
    _put(coordinator, "coordinator-a")
    _put(other, "other-ticket")

    with open_checkpointer(url) as restarted:
        loaded = {
            thread_id: restarted.get_tuple(
                {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
            )
            for thread_id in (department, coordinator, other)
        }
    assert loaded[department].checkpoint["channel_values"]["marker"] == "marketing-a"
    assert loaded[coordinator].checkpoint["channel_values"]["marker"] == "coordinator-a"
    assert loaded[other].checkpoint["channel_values"]["marker"] == "other-ticket"
    markers = {item.checkpoint["channel_values"]["marker"] for item in loaded.values()}
    assert markers == {"marketing-a", "coordinator-a", "other-ticket"}

    with create_engine(url).connect() as conn:
        schemas = {
            row[0]
            for row in conn.exec_driver_sql(
                """
                select table_schema
                from information_schema.tables
                where table_name = 'checkpoints'
                """
            ).all()
        }
    assert schemas == {CHECKPOINT_SCHEMA}


def test_migration_does_not_change_existing_approval_rows() -> None:
    url = _database_url()
    ticket_id = uuid4()
    section_id = uuid4()
    eng = create_engine(url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        _apply(conn, RFP_MIGRATIONS[:-1])
        conn.exec_driver_sql(
            """
            insert into rfp_intake.tickets (
                ticket_id, rfp_id, status, raw_pdf_path, created_at, updated_at
            ) values (
                %(ticket_id)s, %(rfp_id)s, 'intake_complete', 'data/raw/rfp/keep.pdf',
                '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z'
            )
            """,
            {"ticket_id": ticket_id, "rfp_id": uuid4()},
        )
        conn.exec_driver_sql(
            """
            insert into rfp_intake.department_sections (
                section_id, ticket_id, department_id, key_aspects, open_questions,
                approval_status
            ) values (
                %(section_id)s, %(ticket_id)s, 'marketing', '[]'::jsonb, '[]'::jsonb,
                'pending'
            )
            """,
            {"section_id": section_id, "ticket_id": ticket_id},
        )
        before = conn.exec_driver_sql(
            """
            select section_id::text, approval_status, approver, approved_at
            from rfp_intake.department_sections
            """
        ).all()
    with eng.begin() as conn:
        _apply(conn, RFP_MIGRATIONS[-1:])
        after = conn.exec_driver_sql(
            """
            select section_id::text, approval_status, approver, approved_at
            from rfp_intake.department_sections
            """
        ).all()
        count = conn.exec_driver_sql(
            "select count(*) from rfp_intake.department_sections"
        ).scalar()
    assert before == after
    assert before == [(str(section_id), "pending", None, None)]
    assert count == 1
    with eng.begin() as conn:
        conn.exec_driver_sql(
            """
            update rfp_intake.department_sections
            set approval_status = 'changes_requested'
            where section_id = %(section_id)s
            """,
            {"section_id": section_id},
        )
    with pytest.raises(ProgrammingError):
        with eng.begin() as conn:
            conn.exec_driver_sql(
                """
                update rfp_intake.department_sections
                set approval_status = 'request_changes'
                where section_id = %(section_id)s
                """
            )
    eng.dispose()


def test_decision_history_final_document_and_manual_value(engine) -> None:
    when = datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc)
    later = when + timedelta(minutes=5)
    with session() as db:
        ticket = Ticket.create(raw_pdf_path="data/raw/rfp/approval.pdf")
        ticket.set_part1_status("intake_complete")
        ticket.set_part2_status("under_evaluation")
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                budget_range=None,
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="marketing",
                key_aspects=["offer validity"],
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id

    with pytest.raises(DomainConstraintError, match="cannot decide"):
        record_department_decision(
            ticket_id, "marketing", "approved", "Felipe Guerrero", at=when
        )
    with session() as db:
        untouched = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
        assert untouched.approval_status is None
        assert untouched.approver is None

    first = record_department_decision(
        ticket_id,
        "marketing",
        "approved",
        "Camila Ospina",
        comment="Approved as written",
        at=when,
    )
    second = record_department_decision(
        ticket_id,
        "marketing",
        "changes_requested",
        "Camila Ospina",
        comment="Shorten the exclusivity term",
        at=later,
    )
    with session() as db:
        section = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
        history = list(
            db.exec(
                select(ApprovalDecision).where(ApprovalDecision.ticket_id == ticket_id)
            ).all()
        )
    assert section.approval_status == "changes_requested"
    assert section.approver == "Camila Ospina"
    assert section.approved_at == later
    assert {row.decision_id for row in history} == {first.decision_id, second.decision_id}
    assert {row.decision for row in history} == {"approved", "changes_requested"}

    with pytest.raises(ProgrammingError, match="append-only"):
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "update rfp_intake.approval_decisions set comment = 'rewritten'"
            )

    record_manual_annual_value(ticket_id, Decimal("18000"), at=when)
    record_manual_annual_value(ticket_id, Decimal("22000"), at=later)
    estimate = estimate_ticket_annual_value(ticket_id)
    assert estimate.source == "manual"
    assert estimate.actor == "Camila Ospina"
    assert estimate.amount_usd == Decimal("22000.00")
    assert estimate.threshold == "not_above_threshold"

    with session() as db:
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).one()
        meta.budget_range = "$80,000 USD/year"
        db.add(meta)
        db.commit()
    parsed = estimate_ticket_annual_value(ticket_id)
    assert parsed.source == "budget_range"
    assert parsed.amount_usd == Decimal("80000.00")
    assert parsed.threshold == "above_threshold"

    generated = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    with session() as db:
        db.add(
            FinalDocument.create(
                ticket_id=ticket_id,
                sections=[{"department_id": "marketing", "draft": "section"}],
                total_estimated_value=Decimal("80000.00"),
                generated_at=generated,
            )
        )
        db.commit()
        stored = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
        ).one()
        assert stored.total_estimated_value == Decimal("80000.00")
        assert stored.sections[0]["department_id"] == "marketing"
        db.expunge_all()
        db.add(
            FinalDocument.create(
                ticket_id=ticket_id,
                sections=[],
                total_estimated_value=None,
                generated_at=generated,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
