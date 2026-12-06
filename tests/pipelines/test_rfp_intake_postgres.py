"""Live Postgres evidence for RFP intake schema and SQLModel round trips.

Requires ``RFP_INTAKE_TEST_DATABASE_URL`` pointing at an isolated database whose
name contains ``test`` (never the shared ``brasaland`` database). The suite
applies ``20261206194500_create_rfp_intake.sql`` itself.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import Session, select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from data.pipelines.rfp_intake.constants import (  # noqa: E402
    DomainConstraintError,
)
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)
from data.pipelines.rfp_intake.schema_compare import compare_schema  # noqa: E402

_MIGRATIONS = (
    _ROOT
    / "services"
    / "api"
    / "supabase"
    / "migrations"
    / "20261206194500_create_rfp_intake.sql",
    _ROOT
    / "services"
    / "api"
    / "supabase"
    / "migrations"
    / "20261206200000_rfp_tickets_pipeline_failure.sql",
    _ROOT
    / "services"
    / "api"
    / "supabase"
    / "migrations"
    / "20261206210000_rfp_orchestrator_workstreams.sql",
)
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip(
            "RFP_INTAKE_TEST_DATABASE_URL is not set. "
            "In-memory model tests are not Postgres evidence."
        )
    parts = urlsplit(url)
    name = parts.path.lstrip("/").split("?")[0]
    if name in _SHARED:
        pytest.fail(f"refusing to use shared database {name or '(empty)'}")
    if "test" not in name.casefold():
        pytest.fail(f"refusing database without a test marker: {name}")
    return url


@pytest.fixture(scope="module")
def engine():
    url = _database_url()
    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    yield engine
    engine.dispose()


@pytest.fixture()
def db(engine):
    with Session(engine) as session:
        yield session
        session.rollback()


def test_live_schema_matches_sqlmodel(engine) -> None:
    drifts = compare_schema(engine)
    assert drifts == [], drifts


def test_insert_read_update_round_trip(db: Session) -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/roundtrip.pdf")
    assert ticket.status == "analyzing"
    db.add(ticket)
    db.commit()
    db.refresh(ticket)

    meta = RfpMetadata.create(
        ticket_id=ticket.ticket_id,
        client_name="Andes Tech Solutions",
        location="Medellín",
        service_type="weekly catering",
        scope="220 employees, 12 months",
        deadline="2026-09-01",
        departments_needed=["marketing", "operaciones", "procurement"],
        classifier_is_rfp=True,
        classifier_confidence=0.91,
        classifier_reason="Informal RFP with scope and deadline.",
        classifier_detected_departments=["marketing", "operaciones", "procurement"],
        readability_scores={"flesch_reading_ease": 55.0},
    )
    section = DepartmentSection.create(
        ticket_id=ticket.ticket_id,
        department_id="operaciones",
        key_aspects=["Kitchen capacity for 220 covers"],
        open_questions=["Peak week volume not stated"],
        suggested_contact_role="Restaurant Operations — Felipe Guerrero",
    )
    db.add(meta)
    db.add(section)
    db.commit()

    loaded = db.exec(select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)).one()
    loaded_meta = db.exec(
        select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
    ).one()
    loaded_section = db.exec(
        select(DepartmentSection).where(
            DepartmentSection.ticket_id == ticket.ticket_id
        )
    ).one()

    assert loaded.raw_pdf_path == "data/raw/rfp/roundtrip.pdf"
    assert loaded_meta.client_name == "Andes Tech Solutions"
    assert loaded_section.department_id == "operaciones"
    assert loaded_section.draft_content is None

    loaded.set_part1_status("intake_complete")
    loaded.synthesizer_summary = "RFP ready for Sales"
    loaded.synthesizer_payload = {"routing_next": "proposal_generation_queue"}
    db.add(loaded)
    db.commit()
    db.refresh(loaded)

    assert loaded.status == "intake_complete"
    assert loaded.intake_complete_at is not None
    assert loaded.synthesizer_summary == "RFP ready for Sales"

    with pytest.raises(DomainConstraintError, match="Part 1 cannot set"):
        loaded.set_part1_status("waiting_for_approval")


def test_db_rejects_invalid_department_id(engine) -> None:
    ticket_id = uuid4()
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO rfp_intake.tickets (
                    ticket_id, rfp_id, status, raw_pdf_path, created_at, updated_at
                ) VALUES (
                    :ticket_id, :rfp_id, 'analyzing', 'data/raw/rfp/x.pdf',
                    NOW(), NOW()
                )
                """
            ),
            {"ticket_id": ticket_id, "rfp_id": uuid4()},
        )
        with pytest.raises(Exception):
            conn.execute(
                text(
                    """
                    INSERT INTO rfp_intake.department_sections (
                        section_id, ticket_id, department_id, key_aspects, open_questions
                    ) VALUES (
                        :section_id, :ticket_id, 'finance', '[]'::jsonb, '[]'::jsonb
                    )
                    """
                ),
                {"section_id": uuid4(), "ticket_id": ticket_id},
            )
