"""HTTP tests for Part 2 generate trigger and extended GET."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlmodel import Session

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))

from app.config import clear_settings_cache  # noqa: E402
from app.main import app  # noqa: E402
from data.pipelines.rfp_intake.agents.synthesizer import ROUTING_NEXT_PART2  # noqa: E402
from data.pipelines.rfp_intake.constants import suggested_contact_for  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402

_MIGRATIONS = (
    _ROOT / "services/api/supabase/migrations/20261206194500_create_rfp_intake.sql",
    _ROOT / "services/api/supabase/migrations/20261206200000_rfp_tickets_pipeline_failure.sql",
    _ROOT / "services/api/supabase/migrations/20261206210000_rfp_orchestrator_workstreams.sql",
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


def _apply_migrations(url: str) -> None:
    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text("drop schema if exists rfp_intake cascade"))
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    engine.dispose()


@pytest.fixture()
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    _apply_migrations(url)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    monkeypatch.setenv("JWT_SECRET", "test-secret-key-for-auth-suite-32b")
    clear_settings_cache()
    reset_engine()
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")
    monkeypatch.setattr(
        "app.routers.rfp.run_response",
        lambda *args, **kwargs: None,
    )

    with TestClient(app) as client:
        assert (
            client.post(
                "/users",
                json={"email": "rfp2-staff@brasaland.com", "password": "secret-pass"},
            ).status_code
            == 201
        )
        login = client.post(
            "/auth/login",
            json={"email": "rfp2-staff@brasaland.com", "password": "secret-pass"},
        )
        assert login.status_code == 200
        client.headers.update(
            {"Authorization": f"Bearer {login.json()['access_token']}"}
        )
        yield client, url

    clear_settings_cache()
    reset_engine()


def _insert_ready(url: str, *, status: str = "intake_complete", routing: str = ROUTING_NEXT_PART2):
    engine = create_engine(url, pool_pre_ping=True)
    with Session(engine) as db:
        ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
        if status == "intake_complete":
            ticket.set_part1_status("intake_complete")
        elif status == "analyzing":
            pass
        elif status == "discarded":
            ticket.set_part1_status("discarded")
        elif status == "drafting":
            ticket.set_part1_status("intake_complete")
            ticket.set_part2_status("drafting")
        ticket.synthesizer_payload = {
            "ticket_id": str(ticket.ticket_id),
            "routing_next": routing,
            "departments_needed": ["operaciones"],
            "by_department": [
                {
                    "department": "operaciones",
                    "needs": ["ops"],
                    "open_questions": [],
                    "contact": suggested_contact_for("operaciones"),
                }
            ],
        }
        if status == "analyzing" and routing:
            ticket.pipeline_error = None
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Client",
                departments_needed=["operaciones"],
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="operaciones",
                key_aspects=["staffing plan"],
                open_questions=[],
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id
    engine.dispose()
    return ticket_id


def test_generate_unknown_ticket(api):
    client, _url = api
    response = client.post(f"/rfp/tickets/{uuid4()}/generate")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_generate_discarded(api):
    client, url = api
    ticket_id = _insert_ready(url, status="discarded")
    response = client.post(f"/rfp/tickets/{ticket_id}/generate")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "discarded"


def test_generate_not_ready_analyzing(api):
    client, url = api
    ticket_id = _insert_ready(url, status="analyzing")
    response = client.post(f"/rfp/tickets/{ticket_id}/generate")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_intake_complete"


def test_generate_already_claimed(api):
    client, url = api
    ticket_id = _insert_ready(url, status="drafting")
    response = client.post(f"/rfp/tickets/{ticket_id}/generate")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "already_claimed"


def test_generate_double_trigger(api):
    client, url = api
    ticket_id = _insert_ready(url)
    first = client.post(f"/rfp/tickets/{ticket_id}/generate")
    assert first.status_code == 202
    assert first.json()["status"] == "drafting"
    second = client.post(f"/rfp/tickets/{ticket_id}/generate")
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "already_claimed"


def test_generate_missing_routing(api):
    client, url = api
    ticket_id = _insert_ready(url, routing="something_else")
    response = client.post(f"/rfp/tickets/{ticket_id}/generate")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "missing_routing_flag"


def test_get_includes_part2_fields(api):
    client, url = api
    engine = create_engine(url, pool_pre_ping=True)
    with Session(engine) as db:
        ticket = Ticket.create(raw_pdf_path="data/raw/rfp/y.pdf")
        ticket.set_part1_status("intake_complete")
        ticket.set_part2_status("under_evaluation")
        ticket.synthesizer_payload = {
            "ticket_id": str(ticket.ticket_id),
            "routing_next": ROUTING_NEXT_PART2,
            "departments_needed": ["operaciones"],
        }
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Client",
                departments_needed=["operaciones"],
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="operaciones",
                key_aspects=["staffing plan"],
                open_questions=[],
                draft_content="Draft body",
                evaluation_results={
                    "department_id": "operaciones",
                    "readability": {"pass": True, "score": None, "details": {}},
                    "relevance": {
                        "pass": True,
                        "missing_aspects": [],
                        "unsupported_claims": [],
                        "findings": [],
                    },
                    "compliance": {"pass": True, "rule_ids": [], "violations": []},
                    "overall_pass": True,
                    "feedback_for_generator": "",
                    "iterations": 0,
                    "final": True,
                    "needs_human_review": False,
                    "attempts": [
                        {
                            "round": 1,
                            "overall_pass": True,
                            "readability_pass": True,
                            "relevance_pass": True,
                            "compliance_pass": True,
                            "rule_ids": [],
                            "missing_aspects": [],
                        }
                    ],
                },
                approval_status="pending",
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id
    engine.dispose()

    detail = client.get(f"/rfp/tickets/{ticket_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "under_evaluation"
    assert body["departments"][0]["draft_content"] == "Draft body"
    assert body["departments"][0]["evaluation_results"]["iterations"] == 0
    assert body["departments"][0]["approval_status"] == "pending"
    assert body["assignment_tickets"][0]["department"] == "operaciones"
    assert body["part2_progress"]["state"] == "complete"
    assert body["average_iterations"] == 0.0

    listed = client.get("/rfp/tickets")
    assert listed.status_code == 200
    item = next(row for row in listed.json()["items"] if row["ticket_id"] == str(ticket_id))
    assert item["status"] == "under_evaluation"
    assert item["part2_progress"]["state"] == "complete"
