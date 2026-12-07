#!/usr/bin/env python3
"""Reprocess one RFP intake ticket through the dedicated graph (not a second API).

Usage (from repo root):

  DATABASE_URL=... python3 scripts/rfp_intake_reprocess.py --ticket-id <uuid>

Loads root ``.env`` for LLM settings when present. Does not print secrets.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket-id", required=True, help="UUID of an existing ticket")
    parser.add_argument(
        "--root",
        default=str(ROOT),
        help="Repository root (default: parent of scripts/)",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    os.environ.setdefault("BRASALAND_ROOT", str(root))
    _load_dotenv(root / ".env")
    sys.path[:0] = [str(root), str(root / "services" / "api")]

    ticket_id = UUID(args.ticket_id)
    from app.config import clear_settings_cache
    from data.pipelines.rfp_intake.db import reset_engine
    from data.pipelines.rfp_intake.graph import reset_rfp_intake_graph
    from data.pipelines.rfp_intake.runner import run_intake
    from sqlmodel import Session, select
    from data.pipelines.rfp_intake.db import get_engine
    from data.pipelines.rfp_intake.models import Ticket

    clear_settings_cache()
    reset_engine()
    reset_rfp_intake_graph()

    with Session(get_engine()) as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).first()
        if ticket is None:
            print(f"ticket {ticket_id} not found", file=sys.stderr)
            return 2

    from data.pipelines.rfp_response.reprocess import ReprocessRefused

    try:
        run_intake(ticket_id)
    except ReprocessRefused as exc:
        print(str(exc), file=sys.stderr)
        return 1

    with Session(get_engine()) as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
    from datetime import datetime, timezone
    from data.pipelines.rfp_intake.constants import DEFAULT_STALL_THRESHOLD_SECONDS

    threshold = int(
        os.environ.get("RFP_STALL_THRESHOLD_SECONDS", DEFAULT_STALL_THRESHOLD_SECONDS)
    )
    started = ticket.analyzing_at or ticket.updated_at or ticket.created_at
    age = 0.0
    if started is not None:
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - started).total_seconds()
    stalled = (
        ticket.status == "analyzing"
        and not ticket.pipeline_error
        and age >= threshold
    )
    print(
        f"reprocessed ticket_id={ticket.ticket_id} status={ticket.status} "
        f"stalled={stalled} has_pipeline_error={bool(ticket.pipeline_error)}"
    )
    if ticket.pipeline_error:
        print(f"pipeline_error={ticket.pipeline_error[:500]}")
    return 0 if ticket.pipeline_error is None or ticket.status == "discarded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
