"""Contradiction surfacing reaches synthesizer payload (mocked graph)."""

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
from data.pipelines.rfp_intake.agents.synthesizer import (  # noqa: E402
    ROUTING_NEXT_PART2,
    SynthesizerResult,
)
from data.pipelines.rfp_intake.agents.workers import WorkerResult  # noqa: E402
from data.pipelines.rfp_intake.constants import suggested_contact_for  # noqa: E402
from data.pipelines.rfp_intake.db import get_engine, reset_engine  # noqa: E402
from data.pipelines.rfp_intake.graph import reset_rfp_intake_graph  # noqa: E402
from data.pipelines.rfp_intake.models import Ticket  # noqa: E402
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


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if "test" not in name.casefold():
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
    yield tmp_path
    reset_rfp_intake_graph()
    clear_settings_cache()
    reset_engine()
    engine.dispose()


def test_contradiction_appears_in_synthesizer_payload(graph_env, monkeypatch) -> None:
    def fake_classify(markdown, metadata=None, *, chat=None):
        return ClassifierResult(
            is_rfp=True,
            confidence=0.91,
            reason="RFP",
            detected_departments=["marketing", "procurement"],
        )

    def fake_orch(markdown, metadata=None, *, classifier_hint=None, chat=None):
        return OrchestratorResult.model_validate(
            {
                "workstreams": [
                    {
                        "department_id": "marketing",
                        "section_refs": ["m"],
                        "prompt_context": "Sunset Bay Resorts",
                    },
                    {
                        "department_id": "procurement",
                        "section_refs": ["p"],
                        "prompt_context": "Sunset Bay Resorts",
                    },
                ]
            }
        )

    def fake_worker(*, department_id, prompt_context, section_refs=None, metadata=None, chat=None):
        if department_id == "marketing":
            aspects = ["Budget noted as $50,000 USD"]
        else:
            aspects = ["Client range $80,000–$100,000"]
        return WorkerResult(
            department_id=department_id,
            key_aspects=aspects,
            open_questions=[],
            suggested_contact_role=suggested_contact_for(department_id),
        )

    def fake_synth(*, metadata, worker_results, readability_scores=None, chat=None, **kw):
        assert kw.get("contradictions") or metadata.get("contradictions")
        return SynthesizerResult.model_validate(
            {
                "summary": "Sunset Bay brief",
                "by_department": [
                    {
                        "department": row["department_id"],
                        "needs": row["key_aspects"],
                        "open_questions": [],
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

    ticket_id = uuid4()
    relative = store_pdf(ticket_id, (_SEEDS / "brasaland-request-1.pdf").read_bytes())
    with Session(get_engine()) as db:
        db.add(Ticket.create(ticket_id=ticket_id, raw_pdf_path=relative))
        db.commit()

    process_intake(ticket_id)

    with Session(get_engine()) as db:
        loaded = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
    assert loaded.status == "intake_complete"
    assert loaded.synthesizer_payload["ticket_id"] == str(ticket_id)
    assert loaded.synthesizer_payload["routing_next"] == ROUTING_NEXT_PART2
    triggers = [c.get("trigger") for c in loaded.synthesizer_payload["contradictions"]]
    assert "cross_worker_money_mismatch" in triggers
