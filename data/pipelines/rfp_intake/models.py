"""SQLModel entities for RFP intake persistence (BRIEFING §2.3).

Tables live in schema ``rfp_intake``. Part 2–3 columns on DepartmentSection are
nullable and unused by Part 1 writers.

SQLModel ``table=True`` constructors skip Pydantic validation; use ``create``
(or ``model_validate``) when writing application data so constraints run.
ORM row loads continue to use the normal constructor.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Self
from uuid import UUID, uuid4

from pydantic import field_validator, model_validator
from sqlalchemy import Column, DateTime, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from .constants import (
    DomainConstraintError,
    assert_approval_status,
    assert_department_id,
    assert_part1_status,
    assert_part2_status,
    assert_part3_status,
    assert_ticket_status,
)

# Entry to Part 3 is waiting_for_approval from a finished Part 2 status.
# done is only reached from waiting_for_approval.
_PART3_FROM = {
    "waiting_for_approval": frozenset({"under_evaluation", "needs_human_review"}),
    "done": frozenset({"waiting_for_approval"}),
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Ticket(SQLModel, table=True):
    """Intake ticket: PDF path, status, synthesizer output, transition times."""

    __tablename__ = "tickets"
    __table_args__ = {"schema": "rfp_intake"}

    ticket_id: UUID = Field(default_factory=uuid4, primary_key=True)
    rfp_id: UUID = Field(default_factory=uuid4, index=True)
    status: str = Field(default="analyzing", sa_column=Column(Text, nullable=False))
    raw_pdf_path: str = Field(sa_column=Column(Text, nullable=False))
    markdown_path: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    synthesizer_summary: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    synthesizer_payload: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    # Crash surface for background intake (Part 1): status stays analyzing.
    pipeline_error: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    pipeline_failed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    analyzing_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    discarded_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    intake_complete_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    drafting_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    under_evaluation_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    needs_human_review_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    waiting_for_approval_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )
    done_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)

    @field_validator("status")
    @classmethod
    def _status_must_be_known(cls, value: str) -> str:
        return assert_ticket_status(value)

    @model_validator(mode="before")
    @classmethod
    def _default_analyzing_timestamp(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        status = data.get("status", "analyzing")
        if status == "analyzing" and data.get("analyzing_at") is None:
            created = data.get("created_at") or _utcnow()
            data.setdefault("created_at", created)
            data.setdefault("updated_at", created)
            data["analyzing_at"] = created
        return data

    def set_part1_status(self, status: str, *, at: datetime | None = None) -> None:
        """Transition using Part 1 statuses only.

        Re-entry to ``analyzing`` (idempotent reprocess) clears prior terminal
        timestamps so GET / tickets reflect an in-flight run.
        """
        assert_part1_status(status)
        when = at or _utcnow()
        self.status = status
        self.updated_at = when
        if status == "analyzing":
            self.analyzing_at = when
            self.discarded_at = None
            self.intake_complete_at = None
        elif status == "discarded":
            self.discarded_at = when
        elif status == "intake_complete":
            self.intake_complete_at = when

    def set_part2_status(self, status: str, *, at: datetime | None = None) -> None:
        """Transition using Part 2 statuses only.

        Stamps the matching ``*_at`` column and leaves Part 1 and Part 3
        timestamps unchanged. Does not claim a ticket; starting Part 2 is
        ``data.pipelines.rfp_response.claim.claim_for_drafting``.
        """
        assert_part2_status(status)
        when = at or _utcnow()
        self.status = status
        self.updated_at = when
        if status == "drafting":
            self.drafting_at = when
        elif status == "under_evaluation":
            self.under_evaluation_at = when
        elif status == "needs_human_review":
            self.needs_human_review_at = when

    def set_part3_status(self, status: str, *, at: datetime | None = None) -> None:
        """Transition using Part 3 statuses only.

        ``waiting_for_approval`` is legal from ``under_evaluation`` or
        ``needs_human_review``. ``done`` is legal only from
        ``waiting_for_approval``. Stamps the matching ``*_at`` column and
        leaves earlier timestamps in place.
        """
        assert_part3_status(status)
        allowed = _PART3_FROM[status]
        if self.status not in allowed:
            raise DomainConstraintError(
                f"cannot set status {status!r} from {self.status!r}; "
                f"allowed from {sorted(allowed)}"
            )
        when = at or _utcnow()
        self.status = status
        self.updated_at = when
        if status == "waiting_for_approval":
            self.waiting_for_approval_at = when
        elif status == "done":
            self.done_at = when


class RfpMetadata(SQLModel, table=True):
    """RFP metadata, readability scores, and classifier result for one ticket."""

    __tablename__ = "rfp_metadata"
    __table_args__ = {"schema": "rfp_intake"}

    ticket_id: UUID = Field(primary_key=True, foreign_key="rfp_intake.tickets.ticket_id")
    client_name: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    location: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    service_type: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    scope: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    deadline: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    budget_range: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    departments_needed: list[str] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    # BRIEFING names "readability metrics" without listing keys; store the
    # py-readability-metrics payload as a JSON object.
    readability_scores: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    classifier_is_rfp: bool | None = Field(default=None)
    classifier_confidence: float | None = Field(default=None)
    classifier_reason: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    classifier_detected_departments: list[str] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    # Orchestrator vs classifier routing audit (Phase 4a).
    routing_notes: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)

    @field_validator("departments_needed", "classifier_detected_departments")
    @classmethod
    def _departments_must_be_known(
        cls, value: list[str] | None
    ) -> list[str] | None:
        if value is None:
            return None
        return [assert_department_id(item) for item in value]


class DepartmentSection(SQLModel, table=True):
    """Per-department extract for a ticket (Part 1 + reserved Part 2–3 columns)."""

    __tablename__ = "department_sections"
    __table_args__ = (
        UniqueConstraint(
            "ticket_id",
            "department_id",
            name="department_sections_ticket_department_key",
        ),
        {"schema": "rfp_intake"},
    )

    section_id: UUID = Field(default_factory=uuid4, primary_key=True)
    ticket_id: UUID = Field(foreign_key="rfp_intake.tickets.ticket_id", index=True)
    department_id: str = Field(sa_column=Column(Text, nullable=False))
    key_aspects: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False),
    )
    open_questions: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False),
    )
    suggested_contact_role: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    # Orchestrator-scoped worker input (Phase 4a); key_aspects filled in 4b.
    section_refs: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False),
    )
    prompt_context: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    # Parts 2–3 (BRIEFING §2.3); unused by Part 1 writers.
    draft_content: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    evaluation_results: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    approval_status: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True)
    )
    approver: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    approved_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)

    @field_validator("department_id")
    @classmethod
    def _department_must_be_known(cls, value: str) -> str:
        return assert_department_id(value)

    @field_validator("approval_status")
    @classmethod
    def _approval_must_be_known(cls, value: str | None) -> str | None:
        return assert_approval_status(value)
