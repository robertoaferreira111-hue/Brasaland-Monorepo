"""Stubbed Part 3 end-to-end path (CI-safe, no live model).

Drives a Part-2-complete ticket through parallel interrupts, one department
approving while another stays interrupted (trace-proven), a request-changes
round, the CEO gate for an above-threshold value, final document, and ``done``.
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import create_engine
from sqlmodel import select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_approval.config import CEO_NAME  # noqa: E402
from data.pipelines.rfp_approval.coordinator import (  # noqa: E402
    run_coordinator,
    submit_ceo_decision,
)
from data.pipelines.rfp_approval.graph import resume_approval, start_approval  # noqa: E402
from data.pipelines.rfp_approval.models import FinalDocument  # noqa: E402
from data.pipelines.rfp_approval.trace import ticket_trace  # noqa: E402
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}

_DRAFT = (
    "KEEP THIS EXACTLY. The offer is valid for 30 days. "
    "Consistent quality, warm experience, and speed of service."
)
_REVISED = (
    "KEEP THIS EXACTLY — revised after change request. "
    "The offer is valid for 30 days. Setup takes 12 business days."
)


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name or '(empty)'}")
    return url


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)
    clear_settings_cache()
    reset_engine()
    eng = create_engine(url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        conn.exec_driver_sql("drop schema if exists rfp_checkpoint cascade")
        for path in RFP_MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    yield eng
    reset_engine()
    eng.dispose()
    clear_settings_cache()


def _url() -> str:
    return os.environ["DATABASE_URL"]


def _chat(text: str):
    def chat(**kwargs):
        return {"draft_markdown": text, "open_questions": []}

    return chat


def _seed() -> str:
    departments = ["marketing", "operaciones", "procurement"]
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/e2e-approval.pdf",
            synthesizer_payload={"departments_needed": departments},
        )
        ticket.set_part2_status("under_evaluation")
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Sunset Bay Resorts, LLC",
                departments_needed=departments,
                budget_range="$60,000–$75,000 USD",
            )
        )
        for department_id in departments:
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    draft_content=f"{_DRAFT} [{department_id}]",
                    evaluation_results={"needs_human_review": False, "iterations": 0},
                )
            )
        db.commit()
        return ticket.ticket_id


def test_stubbed_part3_path_to_done_with_parallel_trace_and_ceo(engine) -> None:
    ticket_id = _seed()
    pauses = start_approval(ticket_id, database_url=_url(), chat=_chat(_DRAFT))
    by_id = {pause.department_id: pause for pause in pauses}
    assert set(by_id) == {"marketing", "operaciones", "procurement"}
    assert all(pause.interrupted for pause in pauses)

    # One department approves while another remains interrupted.
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat(_DRAFT),
    )
    traced = ticket_trace(ticket_id)
    marketing_rows = [row for row in traced if row["department_id"] == "marketing"]
    operaciones_rows = [row for row in traced if row["department_id"] == "operaciones"]
    assert any(
        row["node"] == "apply_decision"
        and row["output_summary"].get("stored_decision") == "approved"
        for row in marketing_rows
    )
    assert any(row["node"] == "present" and row["status"] == "interrupted" for row in operaciones_rows)
    assert by_id["operaciones"].interrupted is True
    # operaciones checkpoint still interrupted after marketing advanced
    snap_ops = [
        row
        for row in ticket_trace(ticket_id)
        if row["department_id"] == "operaciones" and row["status"] == "interrupted"
    ]
    assert snap_ops

    # Request-changes round on operaciones, then approve the revision.
    resume_approval(
        ticket_id,
        "operaciones",
        "request_changes",
        DEPARTMENTS["operaciones"].owner,
        comment="Remove any internal setting name from this section.",
        database_url=_url(),
        chat=_chat(_REVISED),
    )
    resume_approval(
        ticket_id,
        "operaciones",
        "approve",
        DEPARTMENTS["operaciones"].owner,
        database_url=_url(),
        chat=_chat(_REVISED),
    )
    resume_approval(
        ticket_id,
        "procurement",
        "approve",
        DEPARTMENTS["procurement"].owner,
        database_url=_url(),
        chat=_chat(_DRAFT),
    )

    result = run_coordinator(ticket_id, database_url=_url(), chat=_chat(_DRAFT))
    assert result.ready is False
    assert any("ceo" in reason for reason in result.reasons)

    submit_ceo_decision(
        ticket_id,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("67500.00"),
        comment="Approved for the parsed midpoint.",
        database_url=_url(),
        chat=_chat(_DRAFT),
    )

    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        assert ticket.status == "done"
        assert ticket.done_at is not None
        document = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
        ).one()
    assert document.document_markdown
    assert document.review_markdown
    assert _DRAFT.split()[0] in (document.document_markdown or "")
    assert f"approved by {CEO_NAME}" in (document.review_markdown or "")
    assert "Remove any internal setting name" in str(ticket_trace(ticket_id))
