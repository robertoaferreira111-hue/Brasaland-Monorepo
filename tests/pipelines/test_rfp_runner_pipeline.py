"""Postgres-backed Phase 3 runner: convert → metadata → metrics."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine  # noqa: E402
from data.pipelines.rfp_intake.models import RfpMetadata, Ticket  # noqa: E402
from data.pipelines.rfp_intake.runner import process_intake, run_intake  # noqa: E402
from data.pipelines.rfp_intake.storage import absolute_pdf_path, store_pdf  # noqa: E402

_SEEDS = _ROOT / "rfp-requests" / "brasaland"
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
)
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name}")
    return url


@pytest.fixture()
def pipeline_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    clear_settings_cache()
    reset_engine()
    yield tmp_path, engine
    clear_settings_cache()
    reset_engine()
    engine.dispose()


def _seed_ticket(seed_name: str) -> Ticket:
    from data.pipelines.rfp_intake.db import get_engine

    ticket_id = uuid4()
    content = (_SEEDS / seed_name).read_bytes()
    relative = store_pdf(ticket_id, content)
    ticket = Ticket.create(ticket_id=ticket_id, raw_pdf_path=relative)
    with Session(get_engine()) as db:
        db.add(ticket)
        db.commit()
        db.refresh(ticket)
        return ticket


def test_process_intake_formal_seed(pipeline_env) -> None:
    _root, _engine = pipeline_env
    ticket = _seed_ticket("brasaland-request-1.pdf")
    from data.pipelines.rfp_intake.db import get_engine

    process_intake(ticket.ticket_id)
    with Session(get_engine()) as db:
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
        ).one()
    assert loaded.status == "analyzing"
    assert loaded.markdown_path and loaded.markdown_path.endswith(".md")
    assert (Path(os.environ["BRASALAND_ROOT"]) / loaded.markdown_path).is_file()
    assert meta.client_name and "Sunset Bay" in meta.client_name
    assert meta.readability_scores is not None
    assert meta.classifier_is_rfp is None


def test_process_intake_invalid_seed_null_metadata(pipeline_env) -> None:
    from data.pipelines.rfp_intake.db import get_engine

    ticket = _seed_ticket("brasaland-request-3.pdf")
    process_intake(ticket.ticket_id)
    with Session(get_engine()) as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
        ).one()
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
    assert loaded.status == "analyzing"
    assert meta.deadline is None
    assert meta.budget_range is None
    assert meta.scope is None


def test_run_intake_records_conversion_failure(pipeline_env, monkeypatch) -> None:
    from data.pipelines.rfp_intake.db import get_engine

    ticket = _seed_ticket("brasaland-request-1.pdf")
    absolute_pdf_path(ticket.ticket_id).unlink()
    run_intake(ticket.ticket_id)
    with Session(get_engine()) as db:
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
    assert loaded.status == "analyzing"
    assert loaded.pipeline_error is not None
    assert loaded.pipeline_failed_at is not None
