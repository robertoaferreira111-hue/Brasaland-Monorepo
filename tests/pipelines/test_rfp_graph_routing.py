"""Graph routing: orchestrator never runs on discard path (call-count)."""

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
from data.pipelines.rfp_intake.agents.classifier import ClassifierResult  # noqa: E402
from data.pipelines.rfp_intake.agents.orchestrator import OrchestratorResult  # noqa: E402
from data.pipelines.rfp_intake.db import get_engine, reset_engine  # noqa: E402
from data.pipelines.rfp_intake.graph import reset_rfp_intake_graph  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402
from data.pipelines.rfp_intake.runner import process_intake  # noqa: E402
from data.pipelines.rfp_intake.storage import store_pdf  # noqa: E402

_SEEDS = _ROOT / "rfp-requests" / "brasaland"
_MIGRATIONS = (
    _ROOT
    / "services/api/supabase/migrations/20261206194500_create_rfp_intake.sql",
    _ROOT
    / "services/api/supabase/migrations/20261206200000_rfp_tickets_pipeline_failure.sql",
    _ROOT
    / "services/api/supabase/migrations/20261206210000_rfp_orchestrator_workstreams.sql",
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
def graph_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    reset_rfp_intake_graph()
    yield tmp_path
    reset_rfp_intake_graph()
    clear_settings_cache()
    reset_engine()
    engine.dispose()


def _seed(name: str) -> Ticket:
    ticket_id = uuid4()
    relative = store_pdf(ticket_id, (_SEEDS / name).read_bytes())
    ticket = Ticket.create(ticket_id=ticket_id, raw_pdf_path=relative)
    with Session(get_engine()) as db:
        db.add(ticket)
        db.commit()
        db.refresh(ticket)
        return ticket


def test_discard_path_never_calls_orchestrator(graph_env, monkeypatch) -> None:
    calls = {"orchestrate": 0}

    def fake_classify(markdown, metadata=None, *, chat=None):
        return ClassifierResult(
            is_rfp=False,
            confidence=0.9,
            reason="Franchise inquiry, not an RFP",
            detected_departments=[],
        )

    def fake_orch(*_a, **_k):
        calls["orchestrate"] += 1
        raise AssertionError("orchestrator must not run on discard")

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document", fake_classify
    )
    monkeypatch.setattr("data.pipelines.rfp_intake.nodes.orchestrate", fake_orch)

    ticket = _seed("brasaland-request-3.pdf")
    process_intake(ticket.ticket_id)

    with Session(get_engine()) as db:
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
        ).one()
        sections = list(
            db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket.ticket_id
                )
            ).all()
        )
    assert loaded.status == "discarded"
    assert loaded.discarded_at is not None
    assert meta.classifier_is_rfp is False
    assert sections == []
    assert calls["orchestrate"] == 0


def test_accept_path_runs_orchestrator_and_stays_analyzing(
    graph_env, monkeypatch
) -> None:
    def fake_classify(markdown, metadata=None, *, chat=None):
        return ClassifierResult(
            is_rfp=True,
            confidence=0.94,
            reason="Formal concession RFP",
            detected_departments=["marketing", "operaciones"],
        )

    def fake_orch(markdown, metadata=None, *, classifier_hint=None, chat=None):
        # Use a substring known to exist after MarkItDown on seed 1.
        needle = "Sunset Bay Resorts"
        assert needle in markdown
        return OrchestratorResult.model_validate(
            {
                "workstreams": [
                    {
                        "department_id": dept,
                        "section_refs": [dept],
                        "prompt_context": needle,
                    }
                    for dept in (
                        "marketing",
                        "operaciones",
                        "procurement",
                        "training",
                    )
                ]
            }
        )

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document", fake_classify
    )
    monkeypatch.setattr("data.pipelines.rfp_intake.nodes.orchestrate", fake_orch)

    ticket = _seed("brasaland-request-1.pdf")
    process_intake(ticket.ticket_id)

    with Session(get_engine()) as db:
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
        ).one()
        sections = list(
            db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket.ticket_id
                )
            ).all()
        )
    assert loaded.status == "analyzing"
    assert meta.classifier_is_rfp is True
    assert set(meta.departments_needed or []) == {
        "marketing",
        "operaciones",
        "procurement",
        "training",
    }
    assert meta.routing_notes is not None
    assert "only_in_orchestrator" in meta.routing_notes
    assert len(sections) == 4
    assert all(s.prompt_context for s in sections)
