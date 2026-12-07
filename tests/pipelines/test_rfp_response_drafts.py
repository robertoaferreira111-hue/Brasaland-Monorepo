"""Part 2 first drafts. The model is mocked. Persistence uses the test database."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_intake.agents.synthesizer import ROUTING_NEXT_PART2  # noqa: E402
from data.pipelines.rfp_intake.constants import suggested_contact_for  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine  # noqa: E402
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket  # noqa: E402
from data.pipelines.rfp_response.generators import (  # noqa: E402
    marketing,
    operaciones,
    procurement,
    training,
)
from data.pipelines.rfp_response.generators.plumbing import DepartmentContext  # noqa: E402
from data.pipelines.rfp_response.orchestrator import draft_ticket  # noqa: E402

_MIGRATIONS = (
    _ROOT / "services/api/supabase/migrations/20261206194500_create_rfp_intake.sql",
    _ROOT / "services/api/supabase/migrations/20261206200000_rfp_tickets_pipeline_failure.sql",
    _ROOT / "services/api/supabase/migrations/20261206210000_rfp_orchestrator_workstreams.sql",
)
_GENERATORS = (marketing, operaciones, procurement, training)
_FOCUS = {
    "marketing": "exclusivity",
    "operaciones": "cost per event",
    "procurement": "supplier lead times",
    "training": "certification time",
}
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}


def _context(department_id: str, **overrides: object) -> DepartmentContext:
    data: dict[str, object] = {
        "department_id": department_id,
        "contact": suggested_contact_for(department_id),
        "client_name": "Andes Tech Solutions",
        "location": "Medellín",
    }
    data.update(overrides)
    return DepartmentContext(**data)


def test_each_department_generator_succeeds_with_its_own_focus() -> None:
    for module in _GENERATORS:
        seen: list[str] = []

        def chat(*, system: str, user: str, _seen: list[str] = seen) -> dict[str, object]:
            _seen.append(system)
            return {"draft_markdown": "Section note.", "open_questions": []}

        draft = module.generate(_context(module.DEPARTMENT_ID), chat=chat)
        assert _FOCUS[module.DEPARTMENT_ID] in seen[0].casefold()
        assert "consistent quality" in draft.markdown
        assert "warm experience" in draft.markdown
        assert "speed of service" in draft.markdown
        assert "30 days from issuance" in draft.markdown
        assert "10 business days" in draft.markdown
        assert module.DEPARTMENT_ID not in {"pdf"}


def test_feedback_for_generator_is_in_the_prompt() -> None:
    captured: list[str] = []

    def chat(*, system: str, user: str) -> dict[str, object]:
        captured.append(user)
        return {"draft_markdown": "Revised note.", "open_questions": []}

    marketing.generate(
        _context("marketing"),
        feedback_for_generator="Name the exclusivity window from the handoff.",
        chat=chat,
    )
    assert "Name the exclusivity window from the handoff." in captured[0]


def test_missing_figure_becomes_to_be_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)

    def chat(*, system: str, user: str) -> dict[str, object]:
        return {"draft_markdown": "The price is USD 500.", "open_questions": []}

    draft = procurement.generate(_context("procurement"), chat=chat)
    assert "500" not in draft.markdown
    assert "to be confirmed" in draft.markdown.casefold()
    assert any("500" in question for question in draft.open_questions)


def test_reference_fx_converts_only_a_stated_usd_amount(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RFP_FX_COP_PER_USD", "4000")

    def chat(*, system: str, user: str) -> dict[str, object]:
        return {"draft_markdown": "Budget is USD 60.", "open_questions": []}

    draft = marketing.generate(
        _context("marketing", budget_range="USD 60"),
        chat=chat,
    )
    assert "COP 240000" in draft.markdown
    assert "not an RFP figure" in draft.markdown
    assert "60" in draft.markdown


def test_contradiction_is_surfaced_not_resolved() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {"draft_markdown": "Section note.", "open_questions": []}

    draft = operaciones.generate(
        _context(
            "operaciones",
            low_classifier_confidence=True,
            classifier_confidence=0.62,
            contradictions=[
                {
                    "trigger": "cross_worker_money_mismatch",
                    "departments": ["operaciones", "procurement"],
                    "resolution": "surface_only",
                }
            ],
        ),
        chat=chat,
    )
    assert "low_classifier_confidence" in draft.markdown
    assert "not resolved" in draft.markdown
    assert "cross_worker_money_mismatch" in draft.markdown


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name or '(empty)'}")
    return url


def _seed(
    monkeypatch: pytest.MonkeyPatch,
    departments: list[str],
) -> UUID:
    url = _database_url()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("RFP_FX_COP_PER_USD", raising=False)
    clear_settings_cache()
    reset_engine()
    engine = create_engine(url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        for path in _MIGRATIONS:
            conn.exec_driver_sql(path.read_text(encoding="utf-8"))
    with Session(engine) as db:
        ticket = Ticket.create(raw_pdf_path="data/raw/rfp/drafts.pdf")
        ticket.set_part1_status("intake_complete")
        ticket.synthesizer_payload = {
            "ticket_id": str(ticket.ticket_id),
            "routing_next": ROUTING_NEXT_PART2,
            "departments_needed": departments,
            "by_department": [
                {
                    "department": department_id,
                    "needs": [f"{department_id} need"],
                    "open_questions": [],
                    "contact": suggested_contact_for(department_id),
                }
                for department_id in departments
            ],
            "contradictions": [],
            "low_classifier_confidence": False,
        }
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                location="Medellín",
                departments_needed=departments,
            )
        )
        for department_id in departments:
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    key_aspects=[f"{department_id} aspect"],
                    open_questions=["Volume is not stated"],
                    prompt_context=f"{department_id} extract only",
                    suggested_contact_role=suggested_contact_for(department_id),
                )
            )
        db.commit()
        ticket_id = ticket.ticket_id
    engine.dispose()
    return ticket_id


def test_orchestrator_drafts_only_active_departments_and_does_not_read_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket_id = _seed(monkeypatch, ["marketing", "operaciones", "procurement"])
    calls: list[str] = []

    def chat(*, system: str, user: str) -> dict[str, object]:
        calls.append(system)
        assert "data/raw" not in user
        assert "drafts.pdf" not in user
        return {"draft_markdown": "Section note.", "open_questions": []}

    def _forbid_pdf(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("PDF was opened")

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.convert.convert_ticket_pdf",
        _forbid_pdf,
    )
    outcomes = draft_ticket(ticket_id, chat=chat)
    assert [item.department_id for item in outcomes] == [
        "marketing",
        "operaciones",
        "procurement",
    ]
    assert all(item.ok for item in outcomes)
    assert all("training" not in system for system in calls)
    from data.pipelines.rfp_intake.db import get_engine

    with Session(get_engine()) as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
    assert ticket.status == "drafting"
    assert {row.department_id for row in sections} == {
        "marketing",
        "operaciones",
        "procurement",
    }
    assert all(row.draft_content for row in sections)
    reset_engine()
    clear_settings_cache()


def test_one_department_failure_does_not_block_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket_id = _seed(
        monkeypatch,
        ["marketing", "operaciones", "procurement"],
    )

    def chat(*, system: str, user: str) -> dict[str, object]:
        if "procurement" in system:
            raise RuntimeError("model down")
        return {"draft_markdown": "Section note.", "open_questions": []}

    outcomes = draft_ticket(ticket_id, chat=chat)
    by_id = {item.department_id: item for item in outcomes}
    assert by_id["marketing"].ok is True
    assert by_id["operaciones"].ok is True
    assert by_id["procurement"].ok is False
    from data.pipelines.rfp_intake.db import get_engine

    with Session(get_engine()) as db:
        sections = {
            row.department_id: row
            for row in db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        }
    assert sections["marketing"].draft_content
    assert sections["operaciones"].draft_content
    assert sections["procurement"].draft_content is None
    assert any(
        question.startswith("Generator failed:")
        for question in sections["procurement"].open_questions
    )
    assert sections["marketing"].key_aspects == ["marketing aspect"]
    reset_engine()
    clear_settings_cache()
