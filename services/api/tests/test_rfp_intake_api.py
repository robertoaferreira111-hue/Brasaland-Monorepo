"""HTTP tests for async RFP intake upload, GET, and list.

Requires ``RFP_INTAKE_TEST_DATABASE_URL`` (database name must contain ``test``).
Skips cleanly when that env var is absent.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))

from app.config import clear_settings_cache  # noqa: E402
from app.main import app  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine  # noqa: E402
from data.pipelines.rfp_intake import runner as rfp_runner  # noqa: E402

from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS as _MIGRATIONS  # noqa: E402
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_MIN_PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip(
            "RFP_INTAKE_TEST_DATABASE_URL is not set. "
            "RFP API tests need an isolated Postgres database."
        )
    parts = urlsplit(url)
    name = parts.path.lstrip("/").split("?")[0]
    if name in _SHARED:
        pytest.fail(f"refusing shared database {name or '(empty)'}")
    if "test" not in name.casefold():
        pytest.fail(f"refusing database without a test marker: {name}")
    return url


def _apply_migrations(url: str) -> None:
    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text("drop schema if exists rfp_intake cascade"))
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    engine.dispose()


@pytest.fixture()
def rfp_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    _apply_migrations(url)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    monkeypatch.setenv("JWT_SECRET", "test-secret-key-for-auth-suite-32b")
    monkeypatch.setenv("RFP_MAX_UPLOAD_BYTES", "1048576")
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

    db_path = tmp_path / "auth.json"
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", db_path)
    # API tests use a minimal PDF fixture; stub the router-bound entrypoint so
    # TestClient threads do not race on reset_engine()/MarkItDown. Runner
    # behavior is covered in tests/pipelines/test_rfp_runner_pipeline.py.
    monkeypatch.setattr("app.routers.rfp.run_intake", lambda ticket_id: None)

    with TestClient(app) as client:
        assert (
            client.post(
                "/users",
                json={"email": "rfp-staff@brasaland.com", "password": "secret-pass"},
            ).status_code
            == 201
        )
        login = client.post(
            "/auth/login",
            json={"email": "rfp-staff@brasaland.com", "password": "secret-pass"},
        )
        assert login.status_code == 200
        client.headers.update(
            {"Authorization": f"Bearer {login.json()['access_token']}"}
        )
        yield client, tmp_path

    clear_settings_cache()
    reset_engine()


def test_upload_requires_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    _apply_migrations(url)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")
    clear_settings_cache()
    reset_engine()
    with TestClient(app) as anonymous:
        response = anonymous.post(
            "/rfp/upload",
            files={"file": ("x.pdf", _MIN_PDF, "application/pdf")},
        )
    assert response.status_code == 401


def test_upload_success_creates_ticket_and_file(rfp_client):
    client, root = rfp_client
    response = client.post(
        "/rfp/upload",
        files={"file": ("proposal.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "analyzing"
    ticket_id = body["ticket_id"]

    detail = client.get(f"/rfp/tickets/{ticket_id}")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["status"] == "analyzing"
    assert payload["raw_pdf_path"].endswith(f"{ticket_id}.pdf")
    assert payload["pipeline_error"] is None
    stored = root / payload["raw_pdf_path"]
    assert stored.is_file()
    assert stored.read_bytes().startswith(b"%PDF")
    assert "proposal.pdf" not in payload["raw_pdf_path"]


@pytest.mark.parametrize(
    ("filename", "content_type", "content", "detail_part"),
    [
        ("notes.txt", "text/plain", b"hello", "Only PDF"),
        ("doc.pdf", "application/pdf", b"", "Empty file"),
        ("doc.pdf", "application/pdf", b"not-a-pdf", "Unreadable"),
        ("doc.pdf", "application/msword", _MIN_PDF, "Only PDF"),
    ],
)
def test_upload_validation_rejects(
    rfp_client, filename, content_type, content, detail_part
):
    client, _root = rfp_client
    response = client.post(
        "/rfp/upload",
        files={"file": (filename, content, content_type)},
    )
    assert response.status_code == 400
    assert detail_part in response.json()["detail"]


def test_upload_rejects_oversize(rfp_client, monkeypatch: pytest.MonkeyPatch):
    client, _root = rfp_client
    monkeypatch.setenv("RFP_MAX_UPLOAD_BYTES", "32")
    clear_settings_cache()
    response = client.post(
        "/rfp/upload",
        files={"file": ("big.pdf", _MIN_PDF + (b"x" * 64), "application/pdf")},
    )
    assert response.status_code == 400
    assert "size limit" in response.json()["detail"]


def test_list_newest_first_and_bounded(rfp_client):
    client, _root = rfp_client
    ids = []
    for index in range(3):
        response = client.post(
            "/rfp/upload",
            files={
                "file": (f"{index}.pdf", _MIN_PDF + str(index).encode(), "application/pdf")
            },
        )
        assert response.status_code == 202
        ids.append(response.json()["ticket_id"])

    listed = client.get("/rfp/tickets", params={"limit": 2})
    assert listed.status_code == 200
    body = listed.json()
    assert body["limit"] == 2
    assert len(body["items"]) == 2
    assert body["items"][0]["ticket_id"] == ids[-1]
    assert body["items"][1]["ticket_id"] == ids[-2]
    assert all(item["status"] == "analyzing" for item in body["items"])
    assert "client_name" in body["items"][0]
    assert body["items"][0]["client_name"] is None
    assert body["items"][0]["rfp_id"]
    assert body["items"][0]["location"] is None
    assert body["items"][0]["service_type"] is None
    assert body["items"][0]["classifier_is_rfp"] is None


def test_list_includes_client_name_from_metadata(rfp_client):
    from sqlmodel import Session, select

    from data.pipelines.rfp_intake.db import get_engine
    from data.pipelines.rfp_intake.models import RfpMetadata, Ticket

    client, _root = rfp_client
    response = client.post(
        "/rfp/upload",
        files={"file": ("named.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 202
    ticket_id = response.json()["ticket_id"]
    with Session(get_engine()) as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Sunset Bay Resorts, LLC",
            )
        )
        db.commit()
        rfp_id = str(ticket.rfp_id)
    listed = client.get("/rfp/tickets").json()
    match = next(item for item in listed["items"] if item["ticket_id"] == ticket_id)
    assert match["client_name"] == "Sunset Bay Resorts, LLC"
    assert match["rfp_id"] == rfp_id
    assert match["location"] is None
    assert match["service_type"] is None
    assert match["classifier_is_rfp"] is None


def test_list_includes_sse_recovery_fields(rfp_client):
    from sqlmodel import Session, select

    from data.pipelines.rfp_intake.db import get_engine
    from data.pipelines.rfp_intake.models import RfpMetadata, Ticket

    client, _root = rfp_client
    response = client.post(
        "/rfp/upload",
        files={"file": ("fields.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 202
    ticket_id = response.json()["ticket_id"]
    with Session(get_engine()) as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                location="Medellín",
                service_type="recurring_catering",
                classifier_is_rfp=True,
            )
        )
        db.commit()
        rfp_id = str(ticket.rfp_id)
    listed = client.get("/rfp/tickets").json()
    match = next(item for item in listed["items"] if item["ticket_id"] == ticket_id)
    assert match["rfp_id"] == rfp_id
    assert match["client_name"] == "Andes Tech Solutions"
    assert match["location"] == "Medellín"
    assert match["service_type"] == "recurring_catering"
    assert match["classifier_is_rfp"] is True
    assert match["status"] == "analyzing"


def test_get_missing_ticket_404(rfp_client):
    client, _root = rfp_client
    response = client.get("/rfp/tickets/00000000-0000-0000-0000-000000000099")
    assert response.status_code == 404


def test_pipeline_failure_surfaces_without_leaving_analyzing(rfp_client, monkeypatch):
    client, _root = rfp_client

    def boom(ticket_id):
        # Mimic run_intake's failure path without MarkItDown.
        try:
            raise RuntimeError(f"forced failure for {ticket_id}")
        except Exception as exc:  # noqa: BLE001
            rfp_runner._record_failure(ticket_id, exc)

    monkeypatch.setattr("app.routers.rfp.run_intake", boom)
    response = client.post(
        "/rfp/upload",
        files={"file": ("fail.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 202
    from app.routers.rfp import join_intake_threads

    join_intake_threads()
    ticket_id = response.json()["ticket_id"]
    detail = client.get(f"/rfp/tickets/{ticket_id}").json()
    assert detail["status"] == "analyzing"
    assert detail["pipeline_error"] is not None
    assert "RuntimeError" in detail["pipeline_error"]
    assert detail["pipeline_failed_at"] is not None
    # Failures with pipeline_error are not "stalled" (stalled = silent timeout).
    assert detail["stalled"] is False


def test_stalled_when_analyzing_past_threshold_without_error(
    rfp_client, monkeypatch: pytest.MonkeyPatch
):
    from datetime import datetime, timedelta, timezone

    from sqlmodel import Session, select

    from data.pipelines.rfp_intake.db import get_engine
    from data.pipelines.rfp_intake.models import Ticket

    client, _root = rfp_client
    monkeypatch.setenv("RFP_STALL_THRESHOLD_SECONDS", "60")
    clear_settings_cache()
    response = client.post(
        "/rfp/upload",
        files={"file": ("stall.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 202
    ticket_id = response.json()["ticket_id"]
    with Session(get_engine()) as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        old = datetime.now(timezone.utc) - timedelta(seconds=120)
        ticket.analyzing_at = old
        ticket.updated_at = old
        ticket.pipeline_error = None
        db.add(ticket)
        db.commit()
    detail = client.get(f"/rfp/tickets/{ticket_id}").json()
    assert detail["status"] == "analyzing"
    assert detail["pipeline_error"] is None
    assert detail["stalled"] is True
    listed = client.get("/rfp/tickets").json()
    match = next(item for item in listed["items"] if item["ticket_id"] == ticket_id)
    assert match["stalled"] is True


def test_concurrent_uploads_are_independent(rfp_client):
    client, root = rfp_client

    def _upload(tag: bytes):
        return client.post(
            "/rfp/upload",
            files={"file": ("c.pdf", _MIN_PDF + tag, "application/pdf")},
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_upload, bytes([i])) for i in range(4)]
        responses = [future.result() for future in futures]

    assert all(response.status_code == 202 for response in responses)
    ticket_ids = {response.json()["ticket_id"] for response in responses}
    assert len(ticket_ids) == 4
    for ticket_id in ticket_ids:
        detail = client.get(f"/rfp/tickets/{ticket_id}").json()
        assert detail["status"] == "analyzing"
        assert (root / detail["raw_pdf_path"]).is_file()


def test_upload_returns_before_slow_intake_finishes(rfp_client, monkeypatch):
    """POST must not hold the request (and TinyDB lock) for the pipeline."""
    client, _root = rfp_client
    started = threading.Event()
    release = threading.Event()

    def slow(_ticket_id):
        started.set()
        release.wait(timeout=5)

    monkeypatch.setattr("app.routers.rfp.run_intake", slow)
    t0 = time.perf_counter()
    first = client.post(
        "/rfp/upload",
        files={"file": ("a.pdf", _MIN_PDF + b"a", "application/pdf")},
    )
    second = client.post(
        "/rfp/upload",
        files={"file": ("b.pdf", _MIN_PDF + b"b", "application/pdf")},
    )
    elapsed = time.perf_counter() - t0
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["ticket_id"] != second.json()["ticket_id"]
    assert elapsed < 1.0
    assert started.wait(timeout=2)
    release.set()
    from app.routers.rfp import join_intake_threads

    join_intake_threads()


def test_upload_rolls_back_pdf_when_ticket_insert_fails(
    rfp_client, monkeypatch: pytest.MonkeyPatch
):
    """Phase 2 defect fix: file write then failed commit must not leave orphans."""
    client, root = rfp_client
    from sqlmodel import Session as SQLSession

    def failing_commit(self):
        raise RuntimeError("forced commit failure")

    monkeypatch.setattr(SQLSession, "commit", failing_commit)
    response = client.post(
        "/rfp/upload",
        files={"file": ("orphan.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 500
    rfp_dir = root / "data" / "raw" / "rfp"
    assert list(rfp_dir.glob("*.pdf")) == []


@pytest.fixture()
def rfp_client_live_pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Like rfp_client but does NOT stub run_intake (real graph path)."""
    url = _database_url()
    _apply_migrations(url)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    monkeypatch.setenv("JWT_SECRET", "test-secret-key-for-auth-suite-32b")
    monkeypatch.setenv("RFP_MAX_UPLOAD_BYTES", "1048576")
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
    from data.pipelines.rfp_intake.graph import reset_rfp_intake_graph

    reset_rfp_intake_graph()
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")

    with TestClient(app) as client:
        assert (
            client.post(
                "/users",
                json={"email": "rfp-live@brasaland.com", "password": "secret-pass"},
            ).status_code
            == 201
        )
        login = client.post(
            "/auth/login",
            json={"email": "rfp-live@brasaland.com", "password": "secret-pass"},
        )
        assert login.status_code == 200
        client.headers.update(
            {"Authorization": f"Bearer {login.json()['access_token']}"}
        )
        yield client, tmp_path

    reset_rfp_intake_graph()
    clear_settings_cache()
    reset_engine()


def test_garbage_pdf_records_pipeline_error_without_stubbing_run_intake(
    rfp_client_live_pipeline,
):
    """Real run_intake: unreadable conversion fails; status stays analyzing."""
    client, _root = rfp_client_live_pipeline
    response = client.post(
        "/rfp/upload",
        files={"file": ("garbage.pdf", _MIN_PDF, "application/pdf")},
    )
    assert response.status_code == 202
    from app.routers.rfp import join_intake_threads

    join_intake_threads(timeout=30)
    ticket_id = response.json()["ticket_id"]
    detail = client.get(f"/rfp/tickets/{ticket_id}").json()
    assert detail["status"] == "analyzing"
    assert detail["pipeline_error"] is not None
    assert detail["pipeline_failed_at"] is not None


def test_e2e_seed_pdf_through_upload_and_pipeline_without_stubbing_run_intake(
    rfp_client_live_pipeline, monkeypatch: pytest.MonkeyPatch
):
    """Real seed + real run_intake; LLM agent calls mocked (convert is live)."""
    from data.pipelines.rfp_intake.agents.classifier import ClassifierResult
    from data.pipelines.rfp_intake.agents.orchestrator import OrchestratorResult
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

    client, _root = rfp_client_live_pipeline
    seed = _ROOT / "rfp-requests" / "brasaland" / "brasaland-request-1.pdf"
    response = client.post(
        "/rfp/upload",
        files={"file": ("brasaland-request-1.pdf", seed.read_bytes(), "application/pdf")},
    )
    assert response.status_code == 202
    from app.routers.rfp import join_intake_threads

    join_intake_threads(timeout=60)
    ticket_id = response.json()["ticket_id"]
    detail = client.get(f"/rfp/tickets/{ticket_id}").json()
    assert detail["status"] == "intake_complete"
    assert detail["pipeline_error"] is None
    assert detail["markdown_path"]
    assert detail["synthesizer_summary"]
    assert detail["synthesizer_payload"]["routing_next"] == ROUTING_NEXT_PART2
    assert detail["metadata"]["classifier_is_rfp"] is True
    assert set(detail["metadata"]["departments_needed"]) == {
        "marketing",
        "operaciones",
        "procurement",
        "training",
    }
    assert len(detail["departments"]) == 4
    assert all(d.get("prompt_context") for d in detail["departments"])
    assert all(d.get("key_aspects") for d in detail["departments"])