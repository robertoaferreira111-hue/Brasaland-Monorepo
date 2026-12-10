"""RFP SQL migrations, in filename order.

Tests that rebuild ``rfp_intake`` apply this tuple. The API does not run it.
"""

from __future__ import annotations

from pathlib import Path

_MIGRATIONS = (
    Path(__file__).resolve().parents[3]
    / "services"
    / "api"
    / "supabase"
    / "migrations"
)

RFP_MIGRATIONS: tuple[Path, ...] = (
    _MIGRATIONS / "20261206194500_create_rfp_intake.sql",
    _MIGRATIONS / "20261206200000_rfp_tickets_pipeline_failure.sql",
    _MIGRATIONS / "20261206210000_rfp_orchestrator_workstreams.sql",
    _MIGRATIONS / "20261210040000_rfp_approval_foundations.sql",
    _MIGRATIONS / "20261210060000_rfp_approval_trace_and_facts.sql",
    _MIGRATIONS / "20261210070000_rfp_section_fact_outcomes.sql",
    _MIGRATIONS / "20261210080000_rfp_approval_arbitration.sql",
    _MIGRATIONS / "20261210090000_rfp_final_document.sql",
    _MIGRATIONS / "20261210090100_rfp_review_record.sql",
)
