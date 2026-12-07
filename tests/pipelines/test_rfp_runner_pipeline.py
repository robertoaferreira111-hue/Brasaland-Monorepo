"""Postgres-backed Phase 4a runner: intake graph with mocked model calls."""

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
from data.pipelines.rfp_intake.db import reset_engine  # noqa: E402
from data.pipelines.rfp_intake.graph import reset_rfp_intake_graph  # noqa: E402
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
    # Keep mocked suites offline. Use empty strings so load_dotenv(override=False)
    # cannot refill keys from the local root .env.
    for key in (
        "GENERATION_MODEL",
        "GENERATION_BASE_URL",
        "GENERATION_API_KEY",
        "EMBEDDING_MODEL",
        "EMBEDDING_BASE_URL",
        "EMBEDDING_API_KEY",
    ):
        monkeypatch.setenv(key, "")
    clear_settings_cache()
    reset_engine()
    reset_rfp_intake_graph()
    yield tmp_path, engine
    reset_rfp_intake_graph()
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


def _mock_accept_all_four(monkeypatch: pytest.MonkeyPatch) -> None:
    from data.pipelines.rfp_intake.agents.synthesizer import (
        ROUTING_NEXT_PART2,
        SynthesizerResult,
    )
    from data.pipelines.rfp_intake.agents.workers import WorkerResult
    from data.pipelines.rfp_intake.constants import suggested_contact_for

    def fake_classify(markdown, metadata=None, *, chat=None):
        return ClassifierResult(
            is_rfp=True,
            confidence=0.95,
            reason="Formal RFP",
            detected_departments=[
                "marketing",
                "operaciones",
                "procurement",
                "training",
            ],
        )

    def fake_orch(markdown, metadata=None, *, classifier_hint=None, chat=None):
        needle = "Sunset Bay Resorts"
        assert needle in markdown
        return OrchestratorResult.model_validate(
            {
                "workstreams": [
                    {
                        "department_id": d,
                        "section_refs": [d],
                        "prompt_context": needle,
                    }
                    for d in (
                        "marketing",
                        "operaciones",
                        "procurement",
                        "training",
                    )
                ]
            }
        )

    def fake_worker(*, department_id, prompt_context, section_refs=None, metadata=None, chat=None):
        return WorkerResult(
            department_id=department_id,
            key_aspects=[f"{department_id} aspect"],
            open_questions=[],
            suggested_contact_role=suggested_contact_for(department_id),
        )

    def fake_synth(*, metadata, worker_results, readability_scores=None, chat=None, **_kw):
        return SynthesizerResult.model_validate(
            {
                "summary": "RFP from Sunset Bay Resorts",
                "by_department": [
                    {
                        "department": row["department_id"],
                        "needs": row["key_aspects"],
                        "open_questions": row.get("open_questions") or [],
                        "contact": row["suggested_contact_role"],
                    }
                    for row in worker_results
                ],
                "readability_estimate": "moderate",
                "routing_next": ROUTING_NEXT_PART2,
            }
        )

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document", fake_classify
    )
    monkeypatch.setattr("data.pipelines.rfp_intake.nodes.orchestrate", fake_orch)
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.run_department_worker", fake_worker
    )
    monkeypatch.setattr("data.pipelines.rfp_intake.nodes.synthesize", fake_synth)


def test_process_intake_formal_seed(pipeline_env, monkeypatch) -> None:
    _root, _engine = pipeline_env
    _mock_accept_all_four(monkeypatch)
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
    assert loaded.status == "intake_complete"
    assert loaded.markdown_path and loaded.markdown_path.endswith(".md")
    assert (Path(os.environ["BRASALAND_ROOT"]) / loaded.markdown_path).is_file()
    assert loaded.synthesizer_summary
    assert loaded.synthesizer_payload["ticket_id"] == str(ticket.ticket_id)
    assert meta.client_name and "Sunset Bay" in meta.client_name
    assert meta.readability_scores is not None
    assert meta.classifier_is_rfp is True
    assert set(meta.departments_needed or []) == {
        "marketing",
        "operaciones",
        "procurement",
        "training",
    }


def test_process_intake_invalid_seed_discarded(pipeline_env, monkeypatch) -> None:
    from data.pipelines.rfp_intake.db import get_engine

    def fake_classify(markdown, metadata=None, *, chat=None):
        return ClassifierResult(
            is_rfp=False,
            confidence=0.92,
            reason="Franchise curiosity",
            detected_departments=[],
        )

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document", fake_classify
    )
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.orchestrate",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no orch")),
    )

    ticket = _seed_ticket("brasaland-request-3.pdf")
    process_intake(ticket.ticket_id)
    with Session(get_engine()) as db:
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
        ).one()
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
    assert loaded.status == "discarded"
    assert meta.classifier_is_rfp is False
    assert meta.deadline is None
    assert meta.budget_range is None
    assert meta.scope is None
    assert meta.departments_needed is None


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


def test_schema_violating_classifier_surfaces_pipeline_error(
    pipeline_env, monkeypatch
) -> None:
    from data.pipelines.rfp_intake.agents.classifier import ClassifierSchemaError
    from data.pipelines.rfp_intake.db import get_engine

    def boom(markdown, metadata=None, *, chat=None):
        raise ClassifierSchemaError("classifier schema violation: bad payload")

    monkeypatch.setattr("data.pipelines.rfp_intake.nodes.classify_document", boom)
    ticket = _seed_ticket("brasaland-request-1.pdf")
    run_intake(ticket.ticket_id)
    with Session(get_engine()) as db:
        loaded = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket.ticket_id)
        ).one()
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket.ticket_id)
        ).one()
    assert loaded.status == "analyzing"
    assert "ClassifierSchemaError" in (loaded.pipeline_error or "")
    assert meta.classifier_is_rfp is None


def test_run_intake_does_not_dispose_shared_engine() -> None:
    """Overlapping uploads hang if intake disposes the process-wide engine."""
    import inspect

    from data.pipelines.rfp_intake import runner as runner_mod

    source = inspect.getsource(runner_mod.run_intake)
    assert "reset_engine(" not in source
    assert not hasattr(runner_mod, "reset_engine")
