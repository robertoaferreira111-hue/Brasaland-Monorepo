"""Publish rfp_ticket_created only on the first confirmed valid RFP."""

from __future__ import annotations

import os
import sys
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
from data.pipelines.rfp_intake.agents.classifier import ClassifierResult  # noqa: E402
from data.pipelines.rfp_intake.convert import ConversionError  # noqa: E402
from data.pipelines.rfp_intake.db import get_engine, reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.models import RfpMetadata, Ticket  # noqa: E402
from data.pipelines.rfp_intake.nodes import classifier_node, intake_processing  # noqa: E402
from data.pipelines.rfp_intake.notifications import (  # noqa: E402
    register_publisher,
    reset_for_tests,
)
from data.pipelines.rfp_intake.runner import run_intake  # noqa: E402

from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS as _MIGRATIONS  # noqa: E402

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_KEYS = [
    "ticket_id",
    "rfp_id",
    "client_name",
    "location",
    "service_type",
    "status",
    "created_at",
]


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name}")
    return url


@pytest.fixture()
def events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    reset_for_tests()
    received: list[dict] = []
    register_publisher(received.append)
    yield received
    reset_for_tests()
    reset_engine()
    clear_settings_cache()
    engine.dispose()


def _result(*, is_rfp: bool) -> ClassifierResult:
    return ClassifierResult(
        is_rfp=is_rfp,
        confidence=0.91,
        reason="catering request" if is_rfp else "not an rfp",
        detected_departments=[],
    )


def _insert(**meta: object) -> Ticket:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/sse.pdf")
    with session() as db:
        db.add(ticket)
        db.commit()
        db.refresh(ticket)
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name=meta.get("client_name", "Andes Tech Solutions"),
                location=meta.get("location", "Medellín"),
                service_type=meta.get("service_type", "recurring_catering"),
            )
        )
        db.commit()
        db.refresh(ticket)
    return ticket


def _classify(ticket_id: UUID, *, is_rfp: bool) -> None:
    classifier_node(
        {
            "ticket_id": ticket_id,
            "markdown": "# Catering\nLunch for the Medellín office.",
        }
    )


def _reload(ticket_id: UUID) -> Ticket:
    with session() as db:
        return db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()


def test_insert_does_not_publish(events: list[dict]) -> None:
    _insert()
    assert events == []


def test_classifier_failure_and_discard_do_not_publish(
    events: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = _insert()

    def boom(markdown: str, metadata: dict | None = None, chat=None):
        raise RuntimeError("model down")

    monkeypatch.setattr("data.pipelines.rfp_intake.nodes.classify_document", boom)
    with pytest.raises(RuntimeError, match="model down"):
        _classify(failed.ticket_id, is_rfp=True)
    assert events == []
    assert _reload(failed.ticket_id).status == "analyzing"

    missing = _insert()
    run_intake(missing.ticket_id)
    row = _reload(missing.ticket_id)
    assert row.status == "analyzing"
    assert row.pipeline_error
    assert events == []

    discarded = _insert()
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=False),
    )
    _classify(discarded.ticket_id, is_rfp=False)
    assert _reload(discarded.ticket_id).status == "discarded"
    assert events == []


def test_first_valid_rfp_publishes_exact_payload(
    events: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = _insert(client_name=None, location="Medellín", service_type=None)
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=True),
    )
    _classify(ticket.ticket_id, is_rfp=True)
    assert len(events) == 1
    payload = events[0]
    assert list(payload) == _KEYS
    assert payload["ticket_id"] == str(ticket.ticket_id)
    assert payload["rfp_id"] == str(ticket.rfp_id)
    assert payload["client_name"] is None
    assert payload["location"] == "Medellín"
    assert payload["service_type"] is None
    assert payload["status"] == "analyzing"
    assert payload["created_at"].endswith("Z")


def test_reprocess_reset_and_repeat_confirmation_publish_once(
    events: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=True),
    )
    ticket = _insert()
    _classify(ticket.ticket_id, is_rfp=True)
    assert len(events) == 1

    with pytest.raises(ConversionError):
        intake_processing({"ticket_id": ticket.ticket_id})
    assert _reload(ticket.ticket_id).status == "analyzing"
    assert len(events) == 1

    _classify(ticket.ticket_id, is_rfp=True)
    assert len(events) == 1

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=False),
    )
    _classify(ticket.ticket_id, is_rfp=False)
    assert _reload(ticket.ticket_id).status == "discarded"
    assert len(events) == 1

    with pytest.raises(ConversionError):
        intake_processing({"ticket_id": ticket.ticket_id})
    assert len(events) == 1
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=True),
    )
    _classify(ticket.ticket_id, is_rfp=True)
    assert len(events) == 1


def test_discard_then_first_confirmation_publishes_once(
    events: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = _insert()
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=False),
    )
    _classify(ticket.ticket_id, is_rfp=False)
    with pytest.raises(ConversionError):
        intake_processing({"ticket_id": ticket.ticket_id})
    assert events == []
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=True),
    )
    _classify(ticket.ticket_id, is_rfp=True)
    assert len(events) == 1
    assert events[0]["status"] == "analyzing"


def test_publisher_error_does_not_fail_intake(
    events: list[dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_payload: dict) -> None:
        raise RuntimeError("bus down")

    register_publisher(boom)
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.nodes.classify_document",
        lambda markdown, metadata=None, chat=None: _result(is_rfp=True),
    )
    ticket = _insert()
    _classify(ticket.ticket_id, is_rfp=True)
    assert _reload(ticket.ticket_id).status == "analyzing"
    assert events == []
