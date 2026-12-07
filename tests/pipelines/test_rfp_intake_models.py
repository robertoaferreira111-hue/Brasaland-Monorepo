"""Validate RFP intake domain constants and SQLModel constraints.

No database, network, or LLM calls. Application writes use ``Model.create``
because SQLModel table constructors skip Pydantic validation.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.constants import (  # noqa: E402
    DEPARTMENT_IDS,
    DEPARTMENTS,
    PART1_STATUSES,
    TICKET_STATUSES,
    DomainConstraintError,
    assert_department_id,
    assert_part1_status,
    assert_ticket_status,
    suggested_contact_for,
)
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)


def test_department_ids_match_briefing() -> None:
    assert DEPARTMENT_IDS == frozenset(
        {"marketing", "operaciones", "procurement", "training"}
    )
    assert DEPARTMENTS["marketing"].owner == "Camila Ospina"
    assert DEPARTMENTS["operaciones"].owner == "Felipe Guerrero"
    assert DEPARTMENTS["procurement"].owner == "Lucía Fernández"
    assert DEPARTMENTS["training"].owner == "Jake Morrison"


def test_assert_department_id_accepts_briefing_ids() -> None:
    for department_id in sorted(DEPARTMENT_IDS):
        assert assert_department_id(department_id) == department_id


def test_assert_department_id_rejects_unknown() -> None:
    with pytest.raises(DomainConstraintError, match="invalid department_id"):
        assert_department_id("sales")


def test_part1_statuses_are_exactly_three() -> None:
    assert PART1_STATUSES == frozenset(
        {"analyzing", "intake_complete", "discarded"}
    )
    for status in PART1_STATUSES:
        assert status in TICKET_STATUSES


def test_later_statuses_declared_but_blocked_for_part1() -> None:
    later = (
        "drafting",
        "under_evaluation",
        "needs_human_review",
        "waiting_for_approval",
        "done",
    )
    for status in later:
        assert assert_ticket_status(status) == status
        with pytest.raises(DomainConstraintError, match="Part 1 cannot set"):
            assert_part1_status(status)


def test_ticket_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf", status="queued")


def test_ticket_set_part1_status_records_transition() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    assert ticket.status == "analyzing"
    assert ticket.analyzing_at is not None
    ticket.set_part1_status("intake_complete")
    assert ticket.status == "intake_complete"
    assert ticket.intake_complete_at is not None
    with pytest.raises(DomainConstraintError, match="Part 1 cannot set"):
        ticket.set_part1_status("waiting_for_approval")


def test_rfp_metadata_rejects_unknown_department() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    with pytest.raises(ValidationError):
        RfpMetadata.create(
            ticket_id=ticket.ticket_id,
            departments_needed=["marketing", "legal"],
        )


def test_rfp_metadata_accepts_classifier_fields() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    meta = RfpMetadata.create(
        ticket_id=ticket.ticket_id,
        client_name="Sunset Bay Resorts",
        location="Florida",
        service_type="co-branded concession",
        scope="3 resorts",
        deadline="2026-08-01",
        budget_range="$60–75k USD/year",
        departments_needed=["marketing", "operaciones", "procurement", "training"],
        readability_scores={"flesch_kincaid_grade": 12.0},
        classifier_is_rfp=True,
        classifier_confidence=0.94,
        classifier_reason="Contains scope, pricing request, and deadline.",
        classifier_detected_departments=["marketing", "operaciones"],
    )
    assert meta.classifier_is_rfp is True
    assert meta.departments_needed is not None
    assert len(meta.departments_needed) == 4


def test_department_section_requires_known_department() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    with pytest.raises(ValidationError):
        DepartmentSection.create(
            ticket_id=ticket.ticket_id,
            department_id="finance",
            key_aspects=["x"],
        )


def test_department_section_part1_fields_and_reserved_nulls() -> None:
    ticket = Ticket.create(raw_pdf_path="data/raw/rfp/x.pdf")
    section = DepartmentSection.create(
        ticket_id=ticket.ticket_id,
        department_id="procurement",
        key_aspects=["Estimated ingredient cost for 220 covers/week"],
        open_questions=["Peak season volume not stated"],
        suggested_contact_role=suggested_contact_for("procurement"),
    )
    assert section.draft_content is None
    assert section.evaluation_results is None
    assert section.approval_status is None
    assert section.approver is None
    assert section.approved_at is None
    assert "Lucía Fernández" in (section.suggested_contact_role or "")
