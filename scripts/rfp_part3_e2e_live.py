#!/usr/bin/env python3
"""LIVE end-to-end RFP path: seed PDF → Part 1 → Part 2 → Part 3 → final document.

Labeled LIVE. Uses only an isolated database whose name contains ``test``.
Refuses shared names such as ``brasaland``. Counts model calls for the run.

Usage (from the repository root):

  export RFP_INTAKE_TEST_DATABASE_URL='postgresql://…/brasaland_rfp_part3_live_test'
  export DATABASE_URL="$RFP_INTAKE_TEST_DATABASE_URL"
  # LLM settings come from the gitignored root .env (not printed).
  services/api/.venv/bin/python scripts/rfp_part3_e2e_live.py

Optional:

  --skip-reset   keep existing schemas (default rebuilds rfp_intake + rfp_checkpoint)
  --fx 4000      set RFP_FX_COP_PER_USD for this process only (demo rate)

Outputs a JSON summary on stdout (ticket ids, statuses, model_calls, document
hashes). Does not print credentials or API keys.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
SEEDS = ROOT / "rfp-requests" / "brasaland"
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _refuse_database(url: str) -> str:
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        raise SystemExit(
            f"refusing database {name or '(empty)'}: name must contain 'test' "
            "and must not be a shared template/production name"
        )
    return name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("RFP_INTAKE_TEST_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or "",
        help="Isolated test database URL (must contain 'test')",
    )
    parser.add_argument("--skip-reset", action="store_true")
    parser.add_argument("--fx", default="", help="Optional RFP_FX_COP_PER_USD for this run")
    args = parser.parse_args(argv)
    if not args.database_url.strip():
        raise SystemExit("set --database-url or RFP_INTAKE_TEST_DATABASE_URL")
    db_name = _refuse_database(args.database_url.strip())
    os.environ["DATABASE_URL"] = args.database_url.strip()
    os.environ["RFP_INTAKE_TEST_DATABASE_URL"] = args.database_url.strip()
    # Force the monorepo root so PDF paths match store_pdf / intake nodes even
    # when a prior shell exported BRASALAND_ROOT for another smoke.
    os.environ["BRASALAND_ROOT"] = str(ROOT)
    if args.fx.strip():
        os.environ["RFP_FX_COP_PER_USD"] = args.fx.strip()
    _load_dotenv(ROOT / ".env")
    os.environ["BRASALAND_ROOT"] = str(ROOT)

    sys.path[:0] = [str(ROOT), str(ROOT / "services" / "api")]

    from sqlalchemy import create_engine, text

    from app.config import clear_settings_cache
    from data.pipelines.rfp_approval.config import CEO_NAME
    from data.pipelines.rfp_approval.coordinator import (
        run_coordinator,
        submit_ceo_decision,
    )
    from data.pipelines.rfp_approval.decisions import record_manual_annual_value
    from data.pipelines.rfp_approval.graph import resume_approval, start_approval
    from data.pipelines.rfp_approval.models import FinalDocument
    from data.pipelines.rfp_intake.constants import DEPARTMENTS
    from data.pipelines.rfp_intake.db import reset_engine, session
    from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS
    from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
    from data.pipelines.rfp_intake.runner import run_intake
    from data.pipelines.rfp_intake.storage import store_pdf
    from data.pipelines.rfp_response.claim import claim_for_drafting
    from data.pipelines.rfp_response.loop import run_response
    from sqlmodel import select

    # Count every chat_json call used by generators/evaluators.
    model_calls = {"count": 0}
    import data.pipelines.rfp_response.evaluators.guidelines as guidelines_mod
    import data.pipelines.rfp_response.generators.plumbing as plumbing_mod

    real_guidelines = guidelines_mod.chat_json
    real_plumbing = plumbing_mod.chat_json

    def counting_guidelines(*a, **k):
        model_calls["count"] += 1
        return real_guidelines(*a, **k)

    def counting_plumbing(*a, **k):
        model_calls["count"] += 1
        return real_plumbing(*a, **k)

    guidelines_mod.chat_json = counting_guidelines  # type: ignore[assignment]
    plumbing_mod.chat_json = counting_plumbing  # type: ignore[assignment]

    clear_settings_cache()
    reset_engine()
    eng = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    if not args.skip_reset:
        with eng.begin() as conn:
            conn.execute(text("drop schema if exists rfp_intake cascade"))
            conn.execute(text("drop schema if exists rfp_checkpoint cascade"))
            for path in RFP_MIGRATIONS:
                conn.exec_driver_sql(path.read_text(encoding="utf-8"))

    summary: dict = {
        "label": "LIVE",
        "database": db_name,
        "model_calls": 0,
        "tickets": {},
    }

    def ingest(seed_name: str) -> UUID:
        src = SEEDS / seed_name
        if not src.is_file():
            raise SystemExit(f"missing seed PDF {src}")
        payload = src.read_bytes()
        with session() as db:
            ticket = Ticket.create(raw_pdf_path="pending")
            db.add(ticket)
            db.flush()
            ticket.raw_pdf_path = store_pdf(ticket.ticket_id, payload)
            db.add(ticket)
            db.commit()
            return ticket.ticket_id

    def wait_status(ticket_id: UUID, allowed: set[str], timeout: float = 900.0) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with session() as db:
                row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
                if row.status in allowed:
                    return row.status
                if row.pipeline_error:
                    raise RuntimeError(
                        f"ticket {ticket_id} failed: {row.pipeline_error}"
                    )
            time.sleep(2)
        raise TimeoutError(f"ticket {ticket_id} not in {allowed}")

    # --- request-3: discard ---
    t3 = ingest("brasaland-request-3.pdf")
    run_intake(t3)
    status3 = wait_status(t3, {"discarded", "intake_complete", "analyzing"}, timeout=300)
    if status3 != "discarded":
        # Classifier may briefly stay analyzing; wait for terminal.
        status3 = wait_status(t3, {"discarded"}, timeout=300)
    summary["tickets"]["request-3"] = {
        "ticket_id": str(t3),
        "status": status3,
        "expected": "discarded",
    }

    # --- request-1: formal, CEO, Felipe change round ---
    t1 = ingest("brasaland-request-1.pdf")
    run_intake(t1)
    wait_status(t1, {"intake_complete"})
    claim_for_drafting(t1)
    run_response(t1)
    wait_status(t1, {"under_evaluation", "needs_human_review"}, timeout=1800)
    start_approval(t1, database_url=os.environ["DATABASE_URL"])
    wait_status(t1, {"waiting_for_approval"})
    with session() as db:
        sections = list(
            db.exec(select(DepartmentSection).where(DepartmentSection.ticket_id == t1)).all()
        )
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == t1)).one()
    active = [row.department_id for row in sections]
    for department_id in active:
        owner = DEPARTMENTS[department_id].owner
        if department_id == "operaciones":
            resume_approval(
                t1,
                department_id,
                "request_changes",
                owner,
                comment=(
                    "Please remove the internal setting name from this section "
                    "(LIVE revision round)."
                ),
                database_url=os.environ["DATABASE_URL"],
            )
            # Wait briefly for background-style sync resume (script is sync).
            resume_approval(
                t1,
                department_id,
                "approve",
                owner,
                database_url=os.environ["DATABASE_URL"],
            )
        else:
            resume_approval(
                t1,
                department_id,
                "approve",
                owner,
                database_url=os.environ["DATABASE_URL"],
            )
    result = run_coordinator(t1, database_url=os.environ["DATABASE_URL"])
    if not result.ready:
        # CEO gate for above-threshold parsed value.
        from data.pipelines.rfp_approval.decisions import estimate_ticket_annual_value

        estimated = estimate_ticket_annual_value(t1)
        amount = estimated.amount_usd
        if amount is None:
            raise RuntimeError("request-1 expected a parsed annual value for CEO gate")
        submit_ceo_decision(
            t1,
            "approve",
            CEO_NAME,
            annual_value_usd=Decimal(str(amount)),
            comment="LIVE CEO approval of the parsed annual value.",
            database_url=os.environ["DATABASE_URL"],
        )
    wait_status(t1, {"done"})
    with session() as db:
        doc1 = db.exec(select(FinalDocument).where(FinalDocument.ticket_id == t1)).one()
        ticket1 = db.exec(select(Ticket).where(Ticket.ticket_id == t1)).one()
    summary["tickets"]["request-1"] = {
        "ticket_id": str(t1),
        "status": ticket1.status,
        "client": meta.client_name,
        "departments": active,
        "proposal_sha256": doc1.content_sha256,
        "review_sha256": doc1.review_sha256,
        "value_source": doc1.value_source,
        "total_estimated_value": str(doc1.total_estimated_value)
        if doc1.total_estimated_value is not None
        else None,
        "felipe_change_request": True,
    }

    # --- request-2: unknown/manual annual value ---
    t2 = ingest("brasaland-request-2.pdf")
    run_intake(t2)
    wait_status(t2, {"intake_complete"})
    claim_for_drafting(t2)
    run_response(t2)
    wait_status(t2, {"under_evaluation", "needs_human_review"}, timeout=1800)
    start_approval(t2, database_url=os.environ["DATABASE_URL"])
    wait_status(t2, {"waiting_for_approval"})
    # Camila records a clearly labeled TEST annual value when unknown / for demo.
    test_value = Decimal("10000.00")
    record_manual_annual_value(
        t2,
        test_value,
        database_url=os.environ["DATABASE_URL"],
    )
    with session() as db:
        sections2 = list(
            db.exec(select(DepartmentSection).where(DepartmentSection.ticket_id == t2)).all()
        )
        meta2 = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == t2)).one()
    for section in sections2:
        department_id = section.department_id
        if section.approval_status in {"approved", "rejected"}:
            continue
        resume_approval(
            t2,
            department_id,
            "approve",
            DEPARTMENTS[department_id].owner,
            database_url=os.environ["DATABASE_URL"],
        )
    run_coordinator(t2, database_url=os.environ["DATABASE_URL"])
    wait_status(t2, {"done"})
    with session() as db:
        doc2 = db.exec(select(FinalDocument).where(FinalDocument.ticket_id == t2)).one()
        ticket2 = db.exec(select(Ticket).where(Ticket.ticket_id == t2)).one()
    summary["tickets"]["request-2"] = {
        "ticket_id": str(t2),
        "status": ticket2.status,
        "client": meta2.client_name,
        "manual_annual_value_usd": str(test_value),
        "manual_value_label": "TEST value entered by Camila Ospina",
        "proposal_sha256": doc2.content_sha256,
        "review_sha256": doc2.review_sha256,
        "value_source": doc2.value_source,
    }

    summary["model_calls"] = model_calls["count"]
    print(json.dumps(summary, indent=2, default=str))
    eng.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
