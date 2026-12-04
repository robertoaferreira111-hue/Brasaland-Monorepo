"""Records and errors for the operational memory interface."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


class MemoryError(Exception):
    """Base error for an explicit memory operation."""


class InvalidMemory(MemoryError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProhibitedMemory(MemoryError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class DuplicateActiveMemory(MemoryError):
    def __init__(self, memory_id: str) -> None:
        super().__init__(memory_id)
        self.memory_id = memory_id


class MemoryNotFound(MemoryError):
    def __init__(self, memory_id: str) -> None:
        super().__init__(memory_id)
        self.memory_id = memory_id


class MemoryUnavailable(MemoryError):
    def __init__(self, reason: str = "storage_unavailable") -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: str
    location_key: str
    category: str
    subject_key: str
    subject_display: str
    fact_text: str
    language: str
    status: str
    verification_status: str
    verification_ref: str | None
    verification_process: str | None
    verification_updated_at: datetime | None
    version: int
    approved_session_id: str
    origin_trace_id: str
    actor_id: str | None
    actor_type: str
    approved_at: datetime
    created_at: datetime
    updated_at: datetime
    review_due_at: datetime | None
    expires_at: datetime | None
    proposal_id: str | None
    supersedes_memory_id: str | None
    superseded_by_memory_id: str | None


@dataclass(frozen=True)
class WriteResult:
    record: MemoryRecord
    outcome: str


@dataclass
class Batch:
    """One transaction. Tables are inserted, then active rows are updated."""

    proposals: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    memories: list[dict[str, Any]] = field(default_factory=list)
    audits: list[dict[str, Any]] = field(default_factory=list)
    consolidations: list[dict[str, Any]] = field(default_factory=list)
    supersede: list[dict[str, Any]] = field(default_factory=list)
    expire: list[dict[str, Any]] = field(default_factory=list)
    verify: list[dict[str, Any]] = field(default_factory=list)
    proposal_updates: list[dict[str, Any]] = field(default_factory=list)


def record_from_row(row: dict[str, Any]) -> MemoryRecord:
    return MemoryRecord(
        memory_id=str(row["memory_id"]),
        location_key=row["location_key"],
        category=row["category"],
        subject_key=row["subject_key"],
        subject_display=row["subject_display"],
        fact_text=row["fact_text"],
        language=row["language"],
        status=row["status"],
        verification_status=row["verification_status"],
        verification_ref=row["verification_ref"],
        verification_process=row["verification_process"],
        verification_updated_at=row["verification_updated_at"],
        version=int(row["version"]),
        approved_session_id=row["approved_session_id"],
        origin_trace_id=row["origin_trace_id"],
        actor_id=row["actor_id"],
        actor_type=row["actor_type"],
        approved_at=row["approved_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        review_due_at=row["review_due_at"],
        expires_at=row["expires_at"],
        proposal_id=None if row["proposal_id"] is None else str(row["proposal_id"]),
        supersedes_memory_id=(
            None
            if row["supersedes_memory_id"] is None
            else str(row["supersedes_memory_id"])
        ),
        superseded_by_memory_id=(
            None
            if row["superseded_by_memory_id"] is None
            else str(row["superseded_by_memory_id"])
        ),
    )
