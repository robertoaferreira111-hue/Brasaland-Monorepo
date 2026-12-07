"""Two real Postgres sessions race claim_for_drafting. Exactly one may win.

Uses RFP_INTAKE_TEST_DATABASE_URL only. Refuses a database named brasaland.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_intake.agents.synthesizer import ROUTING_NEXT_PART2  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine  # noqa: E402
from data.pipelines.rfp_intake.models import Ticket  # noqa: E402
from data.pipelines.rfp_response.claim import ClaimRejected, claim_for_drafting  # noqa: E402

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


def test_two_sessions_one_claim_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    url = _database_url()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("RFP_STALL_THRESHOLD_SECONDS", "900")
    clear_settings_cache()
    reset_engine()

    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))

    with Session(engine) as db:
        ticket = Ticket.create(raw_pdf_path="data/raw/rfp/concurrency.pdf")
        ticket.set_part1_status("intake_complete")
        ticket.synthesizer_payload = {
            "ticket_id": str(ticket.ticket_id),
            "routing_next": ROUTING_NEXT_PART2,
            "part1_status": "intake_complete",
        }
        ticket.pipeline_error = None
        db.add(ticket)
        db.commit()
        ticket_id = ticket.ticket_id

    barrier = threading.Barrier(2)
    wins: list[str] = []
    refused: list[str] = []
    unexpected: list[BaseException] = []

    def _race() -> None:
        barrier.wait(timeout=10)
        try:
            claimed = claim_for_drafting(ticket_id)
            wins.append(claimed.status)
        except ClaimRejected as exc:
            refused.append(exc.code)
        except BaseException as exc:  # noqa: BLE001 — surface races that are not a refusal
            unexpected.append(exc)

    threads = [threading.Thread(target=_race) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert unexpected == []
    assert wins == ["drafting"]
    assert refused == ["already_claimed"]

    with Session(engine) as db:
        loaded = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
    assert loaded.status == "drafting"
    assert loaded.drafting_at is not None
    engine.dispose()
    reset_engine()
    clear_settings_cache()
