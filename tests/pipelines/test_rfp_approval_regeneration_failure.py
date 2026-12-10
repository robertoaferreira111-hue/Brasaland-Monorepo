"""Regeneration failure is visible on the approval overview. Stubbed only."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import create_engine
from sqlmodel import select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_approval.graph import resume_approval, start_approval  # noqa: E402
from data.pipelines.rfp_approval.synthesize import approval_overview  # noqa: E402
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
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


def test_failed_regeneration_is_visible_and_recoverable(engine, monkeypatch: pytest.MonkeyPatch) -> None:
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
                budget_range="$10,000 USD",
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="marketing",
                draft_content="Original draft.",
                evaluation_results={"needs_human_review": False},
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id

    start_approval(ticket_id, database_url=_url(), chat=_chat("Original draft."))
    owner = DEPARTMENTS["marketing"].owner

    def boom(*args, **kwargs):
        raise RuntimeError("generator unavailable for the smoke")

    monkeypatch.setattr(
        "data.pipelines.rfp_approval.graph.regenerate_department",
        boom,
    )
    resume_approval(
        ticket_id,
        "marketing",
        "request_changes",
        owner,
        comment="Please name the setup window.",
        database_url=_url(),
        chat=_chat("unused"),
    )
    overview = approval_overview(ticket_id, database_url=_url())
    department = overview["departments"][0]
    assert department["regenerating"] is False
    assert department["regeneration_error"] == "generator unavailable for the smoke"
    assert department["awaiting_decision"] is True
    assert department["draft"] == "Original draft."

    recovered_draft = "Revised draft after recovery. The offer is valid for 30 days."
    recovered_evaluation = {"needs_human_review": False, "iterations": 1}

    def recover(ticket_id, department_id, **kwargs):
        with session() as db:
            row = db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id,
                    DepartmentSection.department_id == department_id,
                )
            ).one()
            row.draft_content = recovered_draft
            row.evaluation_results = recovered_evaluation
            db.add(row)
            db.commit()
        return recovered_draft, recovered_evaluation

    monkeypatch.setattr(
        "data.pipelines.rfp_approval.graph.regenerate_department",
        recover,
    )
    resume_approval(
        ticket_id,
        "marketing",
        "request_changes",
        owner,
        comment="Try again with the setup window.",
        database_url=_url(),
        chat=_chat("unused"),
    )
    recovered = approval_overview(ticket_id, database_url=_url())
    department = recovered["departments"][0]
    assert department["regeneration_error"] is None
    assert department["awaiting_decision"] is True
    assert "Revised draft after recovery" in (department["draft"] or "")
