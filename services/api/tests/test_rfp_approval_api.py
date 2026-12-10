"""HTTP tests for the approval routes. LLM calls are stubbed.

Postgres uses ``RFP_INTAKE_TEST_DATABASE_URL`` (the name contains ``test``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))

from app.config import clear_settings_cache  # noqa: E402
from app.main import app  # noqa: E402
from app.routers.rfp import join_approval_threads  # noqa: E402
from data.pipelines.rfp_approval.config import CEO_NAME  # noqa: E402
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS as _MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402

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
        conn.execute(text("drop schema if exists rfp_checkpoint cascade"))
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    engine.dispose()


def _chat(**kwargs):
    return {
        "draft_markdown": "Revised draft for the test. The offer is valid for 30 days.",
        "open_questions": [],
    }


@pytest.fixture()
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    _apply_migrations(url)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BRASALAND_ROOT", str(tmp_path))
    monkeypatch.setenv("JWT_SECRET", "test-secret-key-for-auth-suite-32b")
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)
    clear_settings_cache()
    reset_engine()
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")
    monkeypatch.setattr("app.routers.rfp.run_response", lambda *args, **kwargs: None)

    import app.routers.rfp as rfp_router

    real_start = rfp_router.start_approval
    real_resume = rfp_router.resume_approval

    def start(*args, **kwargs):
        kwargs["chat"] = _chat
        return real_start(*args, **kwargs)

    def resume(*args, **kwargs):
        kwargs["chat"] = _chat
        return real_resume(*args, **kwargs)

    monkeypatch.setattr(rfp_router, "start_approval", start)
    monkeypatch.setattr(rfp_router, "resume_approval", resume)

    def boom(*args, **kwargs):
        raise AssertionError("model call")

    monkeypatch.setattr("data.pipelines.rfp_response.evaluators.guidelines.chat_json", boom)
    monkeypatch.setattr("data.pipelines.rfp_response.generators.plumbing.chat_json", boom)

    with TestClient(app) as client:
        assert (
            client.post(
                "/users",
                json={"email": "rfp-approval@brasaland.com", "password": "secret-pass"},
            ).status_code
            == 201
        )
        login = client.post(
            "/auth/login",
            json={"email": "rfp-approval@brasaland.com", "password": "secret-pass"},
        )
        assert login.status_code == 200
        client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})
        yield client

    clear_settings_cache()
    reset_engine()


def _seed(*, budget: str | None, draft: str = "KEEP THIS EXACTLY — second line.") -> str:
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/approval.pdf",
            synthesizer_payload={"departments_needed": ["marketing"]},
        )
        ticket.set_part2_status("under_evaluation")
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                departments_needed=["marketing"],
                budget_range=budget,
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="marketing",
                key_aspects=["offer"],
                prompt_context="The client asked for a staffed counter.",
                draft_content=draft,
                evaluation_results={"needs_human_review": True, "iterations": 2},
            )
        )
        db.commit()
        return str(ticket.ticket_id)


def _start(client: TestClient, ticket_id: str) -> None:
    response = client.post(f"/rfp/tickets/{ticket_id}/approval/start")
    assert response.status_code == 202, response.text
    assert response.json()["accepted"] is True
    join_approval_threads()


def test_approval_routes_success_and_errors(api: TestClient) -> None:
    client = api
    owner = DEPARTMENTS["marketing"].owner
    ticket_id = _seed(budget="$10,000 USD")

    missing = client.get(f"/rfp/tickets/{uuid4()}/approval")
    assert missing.status_code == 404

    not_ready = client.get(f"/rfp/tickets/{ticket_id}/approval/document")
    assert not_ready.status_code == 409
    assert not_ready.json()["detail"] == "final document is not ready"

    _start(client, ticket_id)
    overview = client.get(f"/rfp/tickets/{ticket_id}/approval")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["status"] == "waiting_for_approval"
    assert body["ready"] is False
    assert body["final_document"]["available"] is False
    assert body["annual_value"]["amount_usd"] == "10000.00"
    assert body["annual_value"]["source"] == "budget_range"
    department = body["departments"][0]
    assert department["department_id"] == "marketing"
    assert department["owner"] == owner
    assert department["awaiting_decision"] is True
    assert department["needs_human_review"] is True
    assert "change_limit_reached" in department
    assert department["regenerating"] is False
    assert department["regeneration_error"] is None
    assert "KEEP THIS EXACTLY" in department["draft"]
    assert "arbiter" in body["arbitration"][0]
    assert [row["trigger_id"] for row in body["arbitration"]] == [
        "cost-vs-feasibility",
        "setup-sla-breach",
        "ceo-threshold",
    ]
    assert all(row["outcome"] and row["reason"] for row in body["arbitration"])

    trace = client.get(f"/rfp/tickets/{ticket_id}/approval/trace")
    assert trace.status_code == 200
    stamps = [row["started_at"] for row in trace.json()["traces"]]
    assert stamps and stamps == sorted(stamps)

    bad_actor = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/marketing",
        json={"decision": "approve", "actor": "Not An Owner"},
    )
    assert bad_actor.status_code == 409

    missing_comment = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/marketing",
        json={"decision": "request_changes", "actor": owner},
    )
    assert missing_comment.status_code == 400
    assert "comment" in missing_comment.json()["detail"]

    invalid = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/marketing",
        json={"decision": "maybe", "actor": owner},
    )
    assert invalid.status_code == 422

    unknown_department = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/finance",
        json={"decision": "approve", "actor": owner},
    )
    assert unknown_department.status_code == 409
    assert "invalid department_id" in unknown_department.json()["detail"]

    approved = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/marketing",
        json={"decision": "approve", "actor": owner},
    )
    assert approved.status_code == 200, approved.text

    done = client.get(f"/rfp/tickets/{ticket_id}/approval")
    assert done.status_code == 200
    assert done.json()["status"] == "done"
    assert done.json()["ready"] is True
    assert done.json()["final_document"]["available"] is True
    assert done.json()["proposal_cycle_time_seconds"] is not None
    assert done.json()["departments"][0]["approval_time_seconds"] is not None

    document = client.get(f"/rfp/tickets/{ticket_id}/approval/document")
    assert document.status_code == 200, document.text
    payload = document.json()
    assert "KEEP THIS EXACTLY — second line." in payload["proposal_markdown"]
    assert payload["proposal_sha256"]
    assert payload["review_markdown"]
    assert payload["review_sha256"]
    assert "Internal review record" in payload["review_markdown"]
    assert f"- Ticket: {ticket_id}" in payload["review_markdown"]
    assert f"- Ticket: {ticket_id}" not in payload["proposal_markdown"]
    assert "Camila Ospina" not in payload["proposal_markdown"]
    assert "Camila Ospina" in payload["review_markdown"]
    assert "Guideline checks" not in payload["proposal_markdown"]
    assert "Guideline checks" in payload["review_markdown"]
    assert payload["value_source"] == "budget_range"
    assert "- Location: not provided" in payload["proposal_markdown"]
    assert "Medellín" not in payload["proposal_markdown"]

    detail = client.get(f"/rfp/tickets/{ticket_id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["status"] == "done"
    assert "part2_progress" in detail_body
    assert detail_body["approval_progress"]["final_document_available"] is True
    assert detail_body["metadata"]["client_name"] == "Andes Tech Solutions"

    listed = client.get("/rfp/tickets")
    assert listed.status_code == 200
    item = next(row for row in listed.json()["items"] if row["ticket_id"] == ticket_id)
    assert "part2_progress" in item
    assert item["approval_progress"]["final_document_available"] is True

    refused = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/marketing",
        json={"decision": "reject", "actor": owner, "comment": "too late"},
    )
    assert refused.status_code == 409
    assert "done" in refused.json()["detail"]
    again = client.get(f"/rfp/tickets/{ticket_id}/approval/document").json()
    assert again["proposal_sha256"] == payload["proposal_sha256"]
    assert again["review_sha256"] == payload["review_sha256"]

    ceo_late = client.post(
        f"/rfp/tickets/{ticket_id}/approval/ceo",
        json={"decision": "approve", "actor": CEO_NAME, "annual_value_usd": "10000.00"},
    )
    assert ceo_late.status_code == 409

    manual_late = client.post(
        f"/rfp/tickets/{ticket_id}/approval/annual-value",
        json={"amount_usd": "1"},
    )
    assert manual_late.status_code == 409

    anonymous = TestClient(app).get(f"/rfp/tickets/{ticket_id}/approval")
    assert anonymous.status_code == 401


def test_request_changes_is_accepted_and_runs_in_the_background(api: TestClient) -> None:
    client = api
    owner = DEPARTMENTS["marketing"].owner
    ticket_id = _seed(budget="$10,000 USD")
    _start(client, ticket_id)
    response = client.post(
        f"/rfp/tickets/{ticket_id}/approval/decisions/marketing",
        json={"decision": "request_changes", "actor": owner, "comment": "Please name the setup window."},
    )
    assert response.status_code == 202, response.text
    join_approval_threads()
    overview = client.get(f"/rfp/tickets/{ticket_id}/approval").json()
    assert "Revised draft for the test." in overview["departments"][0]["draft"]
    assert overview["final_document"]["available"] is False


def test_manual_value_and_ceo_decision_complete_the_ticket(api: TestClient) -> None:
    client = api
    owner = DEPARTMENTS["marketing"].owner

    unknown = _seed(budget=None)
    _start(client, unknown)
    approved = client.post(
        f"/rfp/tickets/{unknown}/approval/decisions/marketing",
        json={"decision": "approve", "actor": owner},
    )
    assert approved.status_code == 200, approved.text
    waiting = client.get(f"/rfp/tickets/{unknown}/approval").json()
    assert waiting["status"] == "waiting_for_approval"
    assert "annual_value_unknown" in waiting["reasons"]
    negative = client.post(
        f"/rfp/tickets/{unknown}/approval/annual-value",
        json={"amount_usd": "-1"},
    )
    assert negative.status_code == 400
    recorded = client.post(
        f"/rfp/tickets/{unknown}/approval/annual-value",
        json={"amount_usd": "10000"},
    )
    assert recorded.status_code == 200, recorded.text
    manual = client.get(f"/rfp/tickets/{unknown}/approval/document")
    assert manual.status_code == 200, manual.text
    assert "entered manually by Camila Ospina" not in manual.json()["proposal_markdown"]
    assert "entered manually by Camila Ospina" in manual.json()["review_markdown"]
    assert manual.json()["value_source"] == "manual"

    gated = _seed(budget="$80,000 USD")
    _start(client, gated)
    assert (
        client.post(
            f"/rfp/tickets/{gated}/approval/decisions/marketing",
            json={"decision": "approve", "actor": owner},
        ).status_code
        == 200
    )
    pending = client.get(f"/rfp/tickets/{gated}/approval").json()
    assert pending["status"] == "waiting_for_approval"
    assert pending["ceo_gate"]["awaiting_decision"] is True
    assert pending["ceo_gate"]["annual_value_usd"] == "80000.00"
    assert client.get(f"/rfp/tickets/{gated}/approval/document").status_code == 409
    wrong_ceo = client.post(
        f"/rfp/tickets/{gated}/approval/ceo",
        json={"decision": "approve", "actor": owner, "annual_value_usd": "80000.00"},
    )
    assert wrong_ceo.status_code == 409
    decided = client.post(
        f"/rfp/tickets/{gated}/approval/ceo",
        json={
            "decision": "approve",
            "actor": CEO_NAME,
            "annual_value_usd": "80000.00",
            "comment": "Approved for this value.",
        },
    )
    assert decided.status_code == 200, decided.text
    final = client.get(f"/rfp/tickets/{gated}/approval/document")
    assert final.status_code == 200, final.text
    assert f"approved by {CEO_NAME} for 80000.00 USD" not in final.json()["proposal_markdown"]
    assert f"approved by {CEO_NAME} for 80000.00 USD" in final.json()["review_markdown"]
    assert "Approved for this value." in final.json()["review_markdown"]


def test_start_unknown_ticket_is_not_found(api: TestClient) -> None:
    client = api
    response = client.post(f"/rfp/tickets/{uuid4()}/approval/start")
    assert response.status_code == 404
