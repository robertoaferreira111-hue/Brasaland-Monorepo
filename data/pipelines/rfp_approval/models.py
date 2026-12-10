"""SQLModel tables for Part 3 approval persistence. Schema ``rfp_intake``."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Self
from uuid import UUID, uuid4

from pydantic import field_validator
from sqlalchemy import Boolean, Column, DateTime, Integer, Numeric, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from data.pipelines.rfp_intake.constants import (
    APPROVAL_STATUSES,
    assert_department_id,
)

RECORDED_DECISIONS = APPROVAL_STATUSES - {"pending"}


class ApprovalDecision(SQLModel, table=True):
    """Append-only approval, rejection, or change request."""

    __tablename__ = "approval_decisions"
    __table_args__ = {"schema": "rfp_intake"}

    decision_id: UUID = Field(default_factory=uuid4, primary_key=True)
    ticket_id: UUID = Field(foreign_key="rfp_intake.tickets.ticket_id", index=True)
    department_id: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    decision: str = Field(sa_column=Column(Text, nullable=False))
    actor: str = Field(sa_column=Column(Text, nullable=False))
    comment: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    idempotency_key: str | None = Field(
        default=None, sa_column=Column(Text, nullable=True, unique=True)
    )
    created_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)

    @field_validator("department_id")
    @classmethod
    def _department_must_be_known(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return assert_department_id(value)

    @field_validator("decision")
    @classmethod
    def _decision_must_be_recordable(cls, value: str) -> str:
        if value not in RECORDED_DECISIONS:
            raise ValueError(
                f"invalid decision {value!r}; expected one of {sorted(RECORDED_DECISIONS)}"
            )
        return value


class FinalDocument(SQLModel, table=True):
    """One generated proposal per ticket. BRIEFING §2.3. Not a synthesizer."""

    __tablename__ = "final_documents"
    __table_args__ = {"schema": "rfp_intake"}

    ticket_id: UUID = Field(
        primary_key=True, foreign_key="rfp_intake.tickets.ticket_id"
    )
    sections: list[Any] = Field(sa_column=Column(JSONB, nullable=False))
    total_estimated_value: Decimal | None = Field(
        default=None,
        sa_column=Column(Numeric(14, 2), nullable=True),
    )
    generated_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)


class ManualAnnualValueRow(SQLModel, table=True):
    """Attributed manual USD/year figure. Latest row for a ticket is the one used."""

    __tablename__ = "manual_annual_values"
    __table_args__ = {"schema": "rfp_intake"}

    record_id: UUID = Field(default_factory=uuid4, primary_key=True)
    ticket_id: UUID = Field(foreign_key="rfp_intake.tickets.ticket_id", index=True)
    amount_usd: Decimal = Field(sa_column=Column(Numeric(14, 2), nullable=False))
    actor: str = Field(sa_column=Column(Text, nullable=False))
    recorded_at: datetime = Field(
        sa_column=Column(DateTime(timezone=True), nullable=False)
    )

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)


class ApprovalTrace(SQLModel, table=True):
    """One node execution in a department approval thread."""

    __tablename__ = "approval_traces"
    __table_args__ = {"schema": "rfp_intake"}

    trace_id: UUID = Field(default_factory=uuid4, primary_key=True)
    ticket_id: UUID = Field(foreign_key="rfp_intake.tickets.ticket_id", index=True)
    department_id: str = Field(sa_column=Column(Text, nullable=False))
    thread_id: str = Field(sa_column=Column(Text, nullable=False))
    node: str = Field(sa_column=Column(Text, nullable=False))
    actor: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(sa_column=Column(Text, nullable=False))
    started_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    finished_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    input_summary: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    output_summary: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    idempotency_key: str = Field(sa_column=Column(Text, nullable=False, unique=True))

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)

    @field_validator("department_id")
    @classmethod
    def _trace_department_must_be_known(cls, value: str) -> str:
        return assert_department_id(value)


class SectionFact(SQLModel, table=True):
    """One structured figure for one draft version.

    ``status`` is ``present``, ``absent``, or ``ambiguous``. ``absent_reason``
    is null for a present value. Absent reasons are ``not_stated`` and
    ``currency_not_stated``. Ambiguous reasons are ``conflicting_values``,
    ``unclear_unit_basis``, and ``unclear_currency``.
    """

    __tablename__ = "section_facts"
    __table_args__ = (
        UniqueConstraint(
            "ticket_id",
            "department_id",
            "draft_sha256",
            "fact_key",
            name="section_facts_version_key",
        ),
        {"schema": "rfp_intake"},
    )

    fact_id: UUID = Field(default_factory=uuid4, primary_key=True)
    ticket_id: UUID = Field(foreign_key="rfp_intake.tickets.ticket_id", index=True)
    department_id: str = Field(sa_column=Column(Text, nullable=False))
    draft_sha256: str = Field(sa_column=Column(Text, nullable=False))
    fact_key: str = Field(sa_column=Column(Text, nullable=False))
    field: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(sa_column=Column(Text, nullable=False))
    currency: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    unit_basis: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    amount: Decimal | None = Field(
        default=None, sa_column=Column(Numeric(14, 2), nullable=True)
    )
    quantity: Decimal | None = Field(
        default=None, sa_column=Column(Numeric(14, 2), nullable=True)
    )
    span_start: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    span_end: int | None = Field(default=None, sa_column=Column(Integer, nullable=True))
    span_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    absent_reason: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    handoff_sourced: bool | None = Field(
        default=None, sa_column=Column(Boolean, nullable=True)
    )
    extractor: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))

    @classmethod
    def create(cls, **data: Any) -> Self:
        return cls.model_validate(data)

    @field_validator("department_id")
    @classmethod
    def _fact_department_must_be_known(cls, value: str) -> str:
        return assert_department_id(value)
