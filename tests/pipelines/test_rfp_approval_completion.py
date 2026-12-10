"""Final-document synthesis and automatic completion. LLM calls are stubbed.

Postgres cases use ``RFP_INTAKE_TEST_DATABASE_URL`` (the name contains
``test``). No live model call is made.
"""

from __future__ import annotations

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlmodel import select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_approval.config import ARBITRATION_ACTOR, CEO_NAME  # noqa: E402
from data.pipelines.rfp_approval.coordinator import submit_ceo_decision  # noqa: E402
from data.pipelines.rfp_approval.decisions import (  # noqa: E402
    DONE_REFUSAL,
    record_department_decision,
    record_manual_annual_value,
)
from data.pipelines.rfp_approval.graph import (  # noqa: E402
    force_department_changes,
    resume_approval,
    start_approval,
)
from data.pipelines.rfp_approval.models import (  # noqa: E402
    ApprovalDecision,
    ArbitrationRecord,
    FinalDocument,
)
from data.pipelines.rfp_approval.synthesize import (  # noqa: E402
    SynthesisBlocked,
    render_artifacts,
    render_final_document,
    synthesize_document,
)
from data.pipelines.rfp_intake.constants import DEPARTMENTS, DomainConstraintError  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name or '(empty)'}")
    return url


def _apply(conn, paths) -> None:
    for path in paths:
        conn.exec_driver_sql(path.read_text(encoding="utf-8"))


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
        _apply(conn, RFP_MIGRATIONS)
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


def _status(ticket_id) -> str:
    with session() as db:
        return db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one().status


def _rows(ticket_id) -> list[FinalDocument]:
    with session() as db:
        return list(
            db.exec(select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)).all()
        )


def _ready(
    drafts: dict[str, str] | None = None,
    *,
    budget: str | None = "$10,000 USD",
    client_name: str = "Andes Tech Solutions",
) -> object:
    drafts = drafts or {"marketing": "KEEP THIS EXACTLY — second line."}
    departments = list(drafts)
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/approval.pdf",
            synthesizer_payload={"departments_needed": departments},
        )
        ticket.set_part2_status("under_evaluation")
        db.add(ticket)
        db.flush()
        ticket.set_part3_status("waiting_for_approval")
        db.add(ticket)
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name=client_name,
                departments_needed=departments,
                budget_range=budget,
            )
        )
        for department_id, draft in drafts.items():
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    key_aspects=["offer validity"],
                    prompt_context="The client asked for a staffed counter.",
                    draft_content=draft,
                    evaluation_results={"needs_human_review": True, "iterations": 2},
                    approval_status="approved",
                    approver=DEPARTMENTS[department_id].owner,
                    approved_at=_WHEN,
                )
            )
        db.commit()
        return ticket.ticket_id


def _section(ticket_id, department_id: str) -> DepartmentSection:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        db.expunge(row)
        return row


def _set_budget(ticket_id, value: str | None) -> None:
    with session() as db:
        row = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).one()
        row.budget_range = value
        db.add(row)
        db.commit()


def _record(ticket_id, trigger_id: str, resolution: str) -> None:
    with session() as db:
        db.add(
            ArbitrationRecord.create(
                ticket_id=ticket_id,
                trigger_id=trigger_id,
                outcome="fired",
                evidence={"reason": "stored for the refusal test"},
                arbiter=DEPARTMENTS["marketing"].owner,
                actor=ARBITRATION_ACTOR,
                resolution=resolution,
                round=1,
                escalated=resolution == "unresolved_escalated",
                idempotency_key=f"{ticket_id}:{trigger_id}:{uuid4()}",
                created_at=_WHEN,
            )
        )
        db.commit()


def test_resynthesis_is_byte_identical(engine) -> None:
    ticket_id = _ready()
    first = render_artifacts(ticket_id)
    second = render_artifacts(ticket_id)
    assert first.proposal_markdown == second.proposal_markdown
    assert first.review_markdown == second.review_markdown
    assert first.proposal_markdown.encode("utf-8") == second.proposal_markdown.encode("utf-8")
    assert first.review_markdown.encode("utf-8") == second.review_markdown.encode("utf-8")
    stored = synthesize_document(ticket_id, database_url=_url())
    again = synthesize_document(ticket_id, database_url=_url())
    assert stored.document_markdown == again.document_markdown == first.proposal_markdown
    assert stored.review_markdown == again.review_markdown == first.review_markdown
    assert stored.content_sha256 == again.content_sha256
    assert stored.review_sha256 == again.review_sha256
    assert stored.generated_at == again.generated_at
    assert len(_rows(ticket_id)) == 1


def test_approved_text_is_included_verbatim(engine) -> None:
    draft = "KEEP THIS EXACTLY — second line.\nDo not paraphrase."
    ticket_id = _ready({"marketing": draft})
    compiled = render_artifacts(ticket_id)
    assert compiled.sections == [{"department_id": "marketing", "draft_content": draft}]
    assert f"## marketing\n\n{draft}" in compiled.proposal_markdown


def test_absent_metadata_is_not_filled_in(engine) -> None:
    ticket_id = _ready({"marketing": "KEEP THIS EXACTLY — second line."})
    proposal = render_artifacts(ticket_id).proposal_markdown
    assert "- Client: Andes Tech Solutions" in proposal
    assert "- Location: not provided" in proposal
    assert "- Service type: not provided" in proposal
    assert "- Scope: not provided" in proposal
    assert "- Deadline: not provided" in proposal
    assert f"- Ticket: {ticket_id}" not in proposal
    for invented in ("Medellín", "Bogotá", "Miami", "Miami Beach"):
        assert invented not in proposal


def test_proposal_excludes_internal_fields(engine) -> None:
    ticket_id = _ready()
    with session() as db:
        db.add(
            ApprovalDecision.create(
                ticket_id=ticket_id,
                department_id=None,
                decision="approved",
                actor=CEO_NAME,
                comment="Internal CEO note.",
                annual_value_usd=Decimal("10000.00"),
                created_at=_WHEN,
            )
        )
        db.commit()
    compiled = render_artifacts(ticket_id)
    proposal = compiled.proposal_markdown
    review = compiled.review_markdown
    for banned in (
        str(ticket_id),
        "Camila Ospina",
        "Mariana Restrepo",
        "Internal CEO note",
        "cost-vs-feasibility",
        "Guideline checks",
        "parsed from the client budget",
        "entered manually",
        "Estimated annual contract value",
        "Review appendix",
        "Internal review record",
    ):
        assert banned not in proposal
    assert f"- Ticket: {ticket_id}" in review
    assert "Internal review record" in review
    assert "Camila Ospina" in review
    assert "Estimated annual contract value" in review
    assert "cost-vs-feasibility" in review
    assert "Guideline checks" in review


def test_offer_validity_is_stated_once_or_recorded_missing(engine) -> None:
    agreed = _ready(
        {
            "marketing": "The offer is valid for 30 days.",
            "operaciones": "Our offer is valid for 30 days.",
        }
    )
    agreed_head = render_artifacts(agreed).proposal_markdown.split("## marketing")[0]
    assert "30 days" in agreed_head
    assert agreed_head.count("30 days") == 1

    missing = _ready({"marketing": "No period is given."})
    missing_head = render_artifacts(missing).proposal_markdown.split("## marketing")[0]
    assert "not stated" in missing_head

    split = _ready(
        {
            "marketing": "The offer is valid for 30 days.",
            "operaciones": "The offer is valid for 15 days.",
        }
    )
    split_head = render_artifacts(split).proposal_markdown.split("## marketing")[0]
    assert "sections do not state one period" in split_head
    assert "- marketing: 30 days" in split_head
    assert "- operaciones: 15 days" in split_head


def test_department_order_is_fixed_and_inactive_departments_are_omitted(engine) -> None:
    ticket_id = _ready(
        {
            "training": "Training text.",
            "marketing": "Marketing text.",
        }
    )
    compiled = render_artifacts(ticket_id)
    assert [row["department_id"] for row in compiled.sections] == ["marketing", "training"]
    assert compiled.proposal_markdown.index("## marketing") < compiled.proposal_markdown.index(
        "## training"
    )
    assert "## operaciones" not in compiled.proposal_markdown
    assert "## procurement" not in compiled.proposal_markdown


def test_cop_equivalent_uses_only_a_configured_rate(engine, monkeypatch: pytest.MonkeyPatch) -> None:
    ticket_id = _ready()
    monkeypatch.setenv("RFP_FX_COP_PER_USD", "4000")
    with_rate = render_artifacts(ticket_id).review_markdown
    assert "40000000.00 COP (reference conversion at 4000 COP per 1 USD)" in with_rate
    monkeypatch.delenv("RFP_FX_COP_PER_USD")
    without = render_artifacts(ticket_id).review_markdown
    assert "- COP equivalent: not available" in without
    assert "reference conversion" not in without
    assert with_rate != without


def test_guideline_results_are_recorded_and_do_not_block(engine) -> None:
    ticket_id = _ready()
    stored = synthesize_document(ticket_id, database_url=_url())
    assert "These checks are recorded and are not blocking." in (stored.review_markdown or "")
    assert "- passed: false" in (stored.review_markdown or "")
    assert "Guideline checks" not in stored.document_markdown
    assert "marketing /" in (stored.review_markdown or "")
    assert "Reconciliation with Part 2" in (stored.review_markdown or "")
    assert _status(ticket_id) == "done"


def test_guideline_recheck_ignores_ids_and_timestamps(engine) -> None:
    ticket_id = _ready({"marketing": "The offer is valid for 30 days. Consistent quality."})
    compiled = render_artifacts(ticket_id)
    review = compiled.review_markdown
    assert str(ticket_id) in review
    assert "2026-01-02T03:04:05" in review
    findings = review.split("### Findings", 1)[1].split("### Reconciliation", 1)[0]
    assert str(ticket_id) not in findings
    assert "2026-01-02" not in findings
    assert "03:04:05" not in findings


@pytest.mark.parametrize(
    ("reason", "setup_name"),
    [
        ("department_not_approved:marketing", "pending"),
        ("section_rejected:marketing", "rejected"),
        ("conflict_open:cost-vs-feasibility", "open"),
        ("conflict_unresolved_escalated:setup-sla-breach", "escalated"),
        ("conflict_blocked_rejection:cost-vs-feasibility", "blocked"),
        ("annual_value_unknown", "unknown"),
        ("ceo_pending", "ceo_pending"),
        ("ceo_rejected", "ceo_rejected"),
    ],
)
def test_synthesis_refuses_each_readiness_reason(engine, reason: str, setup_name: str) -> None:
    ticket_id = _ready()
    if setup_name == "pending":
        with session() as db:
            row = db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).one()
            row.approval_status = "pending"
            row.approver = None
            row.approved_at = None
            db.add(row)
            db.commit()
    elif setup_name == "rejected":
        with session() as db:
            row = db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).one()
            row.approval_status = "rejected"
            db.add(row)
            db.commit()
    elif setup_name == "open":
        _record(ticket_id, "cost-vs-feasibility", "request_changes")
    elif setup_name == "escalated":
        _record(ticket_id, "setup-sla-breach", "unresolved_escalated")
    elif setup_name == "blocked":
        _record(ticket_id, "cost-vs-feasibility", "blocked_rejection")
    elif setup_name == "unknown":
        _set_budget(ticket_id, None)
    elif setup_name == "ceo_pending":
        _set_budget(ticket_id, "$80,000 USD")
    elif setup_name == "ceo_rejected":
        _set_budget(ticket_id, "$80,000 USD")
        with session() as db:
            db.add(
                ApprovalDecision.create(
                    ticket_id=ticket_id,
                    department_id=None,
                    decision="rejected",
                    actor=CEO_NAME,
                    comment="No.",
                    annual_value_usd=Decimal("80000.00"),
                    created_at=_WHEN,
                )
            )
            db.commit()
    with pytest.raises(SynthesisBlocked) as caught:
        synthesize_document(ticket_id, database_url=_url())
    assert reason in caught.value.reasons
    assert _status(ticket_id) == "waiting_for_approval"
    assert _rows(ticket_id) == []


def test_completion_runs_after_the_last_department_approval(engine) -> None:
    draft = "KEEP THIS EXACTLY — second line."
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
                draft_content=draft,
                evaluation_results={"needs_human_review": False},
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id
    start_approval(ticket_id, database_url=_url(), chat=_chat(draft))
    assert _status(ticket_id) == "waiting_for_approval"
    assert _rows(ticket_id) == []
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat(draft),
    )
    assert _status(ticket_id) == "done"
    rows = _rows(ticket_id)
    assert len(rows) == 1
    assert draft in (rows[0].document_markdown or "")
    assert "cost-vs-feasibility: outcome" not in (rows[0].document_markdown or "")
    assert "cost-vs-feasibility: outcome" in (rows[0].review_markdown or "")
    assert rows[0].value_source == "budget_range"
    assert rows[0].total_estimated_value == Decimal("10000.00")
    assert rows[0].review_sha256


def test_completion_runs_after_the_ceo_approval(engine) -> None:
    draft = "KEEP THIS EXACTLY — second line."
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
                client_name="Sunset Bay Resorts",
                departments_needed=["marketing"],
                budget_range="$80,000 USD",
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="marketing",
                draft_content=draft,
                evaluation_results={"needs_human_review": False},
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id
    start_approval(ticket_id, database_url=_url(), chat=_chat(draft))
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat(draft),
    )
    assert _status(ticket_id) == "waiting_for_approval"
    assert _rows(ticket_id) == []
    submit_ceo_decision(
        ticket_id,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("80000.00"),
        comment="Approved for this value.",
        database_url=_url(),
        chat=_chat(draft),
    )
    assert _status(ticket_id) == "done"
    row = _rows(ticket_id)[0]
    proposal = row.document_markdown or ""
    review = row.review_markdown or ""
    assert f"approved by {CEO_NAME} for 80000.00 USD" not in proposal
    assert "Approved for this value." not in proposal
    assert f"approved by {CEO_NAME} for 80000.00 USD" in review
    assert "Approved for this value." in review
    assert "not_evaluable" in review


def test_crash_between_document_and_done_is_recovered(engine) -> None:
    ticket_id = _ready()

    def crash() -> None:
        raise RuntimeError("crash between store and done")

    with pytest.raises(RuntimeError, match="crash between store and done"):
        synthesize_document(ticket_id, database_url=_url(), on_document_stored=crash)
    assert _status(ticket_id) == "waiting_for_approval"
    crashed = _rows(ticket_id)
    assert len(crashed) == 1
    assert crashed[0].document_markdown
    recovered = synthesize_document(ticket_id, database_url=_url())
    assert _status(ticket_id) == "done"
    assert len(_rows(ticket_id)) == 1
    assert recovered.content_sha256 == crashed[0].content_sha256
    assert recovered.review_sha256 == crashed[0].review_sha256
    assert recovered.document_markdown == crashed[0].document_markdown
    assert recovered.review_markdown == crashed[0].review_markdown


def test_concurrent_completion_stores_one_document(engine) -> None:
    ticket_id = _ready()

    def once() -> str:
        return synthesize_document(ticket_id, database_url=_url()).content_sha256

    with ThreadPoolExecutor(max_workers=2) as pool:
        hashes = list(pool.map(lambda _: once(), (1, 2)))
    assert hashes[0] == hashes[1]
    assert len(_rows(ticket_id)) == 1
    assert _status(ticket_id) == "done"


def test_done_refuses_later_approval_changes(engine) -> None:
    ticket_id = _ready()
    stored = synthesize_document(ticket_id, database_url=_url())
    before = stored.document_markdown
    before_review = stored.review_markdown
    with pytest.raises(DomainConstraintError, match=DONE_REFUSAL):
        resume_approval(
            ticket_id,
            "marketing",
            "reject",
            DEPARTMENTS["marketing"].owner,
            database_url=_url(),
            chat=_chat("unused"),
        )
    with pytest.raises(DomainConstraintError, match=DONE_REFUSAL):
        force_department_changes(
            ticket_id,
            "marketing",
            comment="trigger=cost-vs-feasibility; arbiter=Camila Ospina; no",
            trigger_id="cost-vs-feasibility",
            arbiter=DEPARTMENTS["marketing"].owner,
            database_url=_url(),
            chat=_chat("unused"),
        )
    with pytest.raises(DomainConstraintError, match=DONE_REFUSAL):
        record_manual_annual_value(ticket_id, Decimal("1"), database_url=_url())
    with pytest.raises(DomainConstraintError, match=DONE_REFUSAL):
        submit_ceo_decision(
            ticket_id,
            "approve",
            CEO_NAME,
            annual_value_usd=Decimal("10000.00"),
            database_url=_url(),
        )
    with pytest.raises(DomainConstraintError, match=DONE_REFUSAL):
        record_department_decision(
            ticket_id,
            "marketing",
            "rejected",
            DEPARTMENTS["marketing"].owner,
        )
    assert _status(ticket_id) == "done"
    assert len(_rows(ticket_id)) == 1
    assert _rows(ticket_id)[0].document_markdown == before
    assert _rows(ticket_id)[0].review_markdown == before_review
    assert _section(ticket_id, "marketing").approval_status == "approved"


def test_example_artifacts_for_above_threshold_ceo_and_not_evaluable(engine) -> None:
    draft = (
        "KEEP THIS EXACTLY — second line.\n"
        "The offer is valid for 30 days. Consistent quality, warm experience, "
        "and speed of service."
    )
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
                client_name="Sunset Bay Resorts",
                location="Florida",
                service_type="Concession",
                scope="Three properties",
                deadline="September 2, 2026",
                departments_needed=["marketing"],
                budget_range="$80,000 USD",
            )
        )
        db.add(
            DepartmentSection.create(
                ticket_id=ticket.ticket_id,
                department_id="marketing",
                draft_content=draft,
                evaluation_results={
                    "needs_human_review": False,
                    "compliance": {
                        "pass": False,
                        "rule_ids": ["GUIDELINE_OFFER_VALIDITY_30_DAYS"],
                        "violations": ["Offer must state a 30-day validity."],
                    },
                },
            )
        )
        db.commit()
        ticket_id = ticket.ticket_id
    start_approval(ticket_id, database_url=_url(), chat=_chat(draft))
    resume_approval(
        ticket_id,
        "marketing",
        "approve",
        DEPARTMENTS["marketing"].owner,
        database_url=_url(),
        chat=_chat(draft),
    )
    submit_ceo_decision(
        ticket_id,
        "approve",
        CEO_NAME,
        annual_value_usd=Decimal("80000.00"),
        comment="Approved for this value.",
        database_url=_url(),
        chat=_chat(draft),
    )
    row = _rows(ticket_id)[0]
    print("EXAMPLE_PROPOSAL_BEGIN")
    print(row.document_markdown)
    print("EXAMPLE_PROPOSAL_END")
    print("EXAMPLE_REVIEW_BEGIN")
    print(row.review_markdown)
    print("EXAMPLE_REVIEW_END")
    assert "Sunset Bay Resorts" in (row.document_markdown or "")
    assert f"- Ticket: {ticket_id}" not in (row.document_markdown or "")
    assert f"- Ticket: {ticket_id}" in (row.review_markdown or "")
    assert f"approved by {CEO_NAME} for 80000.00 USD" in (row.review_markdown or "")
    assert "not_evaluable" in (row.review_markdown or "")
    assert "Reconciliation with Part 2" in (row.review_markdown or "")
