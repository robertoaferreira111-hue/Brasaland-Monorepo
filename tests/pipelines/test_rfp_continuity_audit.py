"""Continuity audit across Parts 1–3 statuses (stubbed, CI-safe).

Checks status progression, monotonic detail timestamps, no orphan statuses,
and that Part 2 draft text survives into the Part 3 final proposal.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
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
from data.pipelines.rfp_approval.models import FinalDocument  # noqa: E402
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_ALLOWED = frozenset(
    {
        "analyzing",
        "discarded",
        "intake_complete",
        "drafting",
        "under_evaluation",
        "needs_human_review",
        "waiting_for_approval",
        "done",
    }
)
_DRAFT = "CONTINUITY MARKER — offer valid for 30 days."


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


def _chat(**kwargs):
    return {"draft_markdown": _DRAFT, "open_questions": []}


def test_status_progression_is_monotonic_and_preserves_draft(engine) -> None:
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/continuity.pdf",
            synthesizer_payload={
                "departments_needed": ["marketing"],
                "routing_next": "proposal_generation_queue",
            },
        )
        # Simulate Part 1 → Part 2 clocks explicitly.
        ticket.set_part1_status("analyzing", at=t0)
        ticket.set_part1_status("intake_complete", at=t0 + timedelta(minutes=5))
        ticket.set_part2_status("drafting", at=t0 + timedelta(minutes=10))
        ticket.set_part2_status("under_evaluation", at=t0 + timedelta(minutes=20))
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
                draft_content=_DRAFT,
                evaluation_results={"needs_human_review": False},
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id

    with session() as db:
        row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        assert row.status in _ALLOWED
        stamps = [
            row.analyzing_at,
            row.intake_complete_at,
            row.drafting_at,
            row.under_evaluation_at,
        ]
        assert all(stamps)
        assert stamps == sorted(stamps)

    start_approval(ticket_id, database_url=_url(), chat=_chat)
    with session() as db:
        row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        assert row.status == "waiting_for_approval"
        assert row.waiting_for_approval_at is not None
        assert row.under_evaluation_at <= row.waiting_for_approval_at

    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat,
    )
    with session() as db:
        row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        assert row.status == "done"
        assert row.status in _ALLOWED
        assert row.done_at is not None
        assert row.waiting_for_approval_at <= row.done_at
        document = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
        ).one()
        assert _DRAFT in (document.document_markdown or "")
        section = db.exec(
            select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
        ).one()
        assert section.draft_content == _DRAFT
        assert section.approval_status == "approved"
