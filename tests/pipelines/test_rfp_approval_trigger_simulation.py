"""Labeled fixture simulations for BRIEFING §7 triggers (not natural drafts).

Natural Part 2 drafts rarely encode contradictory cost/price or sub-10-day
setup promises. These cases inject structured drafts so each trigger fires
and resolves with the fixed arbiter / forced-change path.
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
from data.pipelines.rfp_approval.config import (  # noqa: E402
    ARBITRATION_ACTOR,
    CEO_NAME,
)
from data.pipelines.rfp_approval.coordinator import (  # noqa: E402
    run_coordinator,
    submit_ceo_decision,
)
from data.pipelines.rfp_approval.graph import resume_approval, start_approval  # noqa: E402
from data.pipelines.rfp_approval.models import ArbitrationRecord  # noqa: E402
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


def _chat(text: str = "The offer is valid for 30 days. Setup takes 12 business days."):
    def chat(**kwargs):
        return {"draft_markdown": text, "open_questions": []}

    return chat


def _seed(drafts: dict[str, str], *, budget: str | None = "$10,000 USD") -> str:
    departments = list(drafts)
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/trigger-sim.pdf",
            synthesizer_payload={"departments_needed": departments},
        )
        ticket.set_part2_status("under_evaluation")
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Trigger Simulation Client",
                departments_needed=departments,
                budget_range=budget,
            )
        )
        for department_id, draft in drafts.items():
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    draft_content=draft,
                    evaluation_results={"needs_human_review": False},
                )
            )
        db.commit()
        return ticket.ticket_id


def _records(ticket_id: str) -> list[tuple[str, str, str | None]]:
    with session() as db:
        rows = list(
            db.exec(
                select(ArbitrationRecord).where(
                    ArbitrationRecord.ticket_id == ticket_id
                )
            ).all()
        )
    return [(row.trigger_id, row.outcome, row.arbiter) for row in rows]


def test_simulation_cost_vs_feasibility_fires_and_forces_changes(engine) -> None:
    """Simulation: procurement cost cannot support operaciones price."""
    ticket_id = _seed(
        {
            "operaciones": "The price is $40 USD per cover.",
            "procurement": "The ingredient cost estimate is $45 USD per cover.",
        }
    )
    start_approval(ticket_id, database_url=_url(), chat=_chat())
    fired = [
        row
        for row in _records(ticket_id)
        if row[0] == "cost-vs-feasibility" and row[1] == "fired"
    ]
    assert fired
    assert fired[0][2] == DEPARTMENTS["marketing"].owner
    with session() as db:
        sections = list(
            db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id
                )
            ).all()
        )
    assert {row.approver for row in sections} == {ARBITRATION_ACTOR}
    assert {row.approval_status for row in sections} == {"changes_requested"}


def test_simulation_setup_sla_breach_fires_with_operaciones_arbiter(engine) -> None:
    """Simulation: a section promises setup under 10 business days."""
    ticket_id = _seed(
        {
            "marketing": "Setup takes 6 business days.",
            "operaciones": "Setup takes 6 business days.",
            "training": "We will confirm the details with the client.",
        }
    )
    start_approval(ticket_id, database_url=_url(), chat=_chat())
    run_coordinator(ticket_id, database_url=_url(), chat=_chat())
    fired = [
        row
        for row in _records(ticket_id)
        if row[0] == "setup-sla-breach" and row[1] == "fired"
    ]
    assert fired
    assert fired[0][2] == DEPARTMENTS["operaciones"].owner


def test_simulation_ceo_threshold_blocks_until_ceo_approves(engine) -> None:
    """Simulation: above-threshold annual value requires Mariana Restrepo."""
    ticket_id = _seed(
        {"marketing": "Brand terms only. The offer is valid for 30 days."},
        budget="$80,000 USD",
    )
    start_approval(ticket_id, database_url=_url(), chat=_chat())
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat(),
    )
    result = run_coordinator(ticket_id, database_url=_url(), chat=_chat())
    assert result.ready is False
    fired = [
        row
        for row in _records(ticket_id)
        if row[0] == "ceo-threshold" and row[1] == "fired"
    ]
    assert fired
    assert fired[0][2] == CEO_NAME
    submit_ceo_decision(
        ticket_id,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("80000.00"),
        database_url=_url(),
        chat=_chat(),
    )
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
    assert ticket.status == "done"
