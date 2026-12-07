"""LangGraph state for the dedicated rfp_intake graph."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID


class RfpIntakeState(TypedDict, total=False):
    ticket_id: UUID
    markdown: str
    metadata: dict[str, Any]
    classifier: dict[str, Any]
    workstreams: list[dict[str, Any]]
    worker_results: list[dict[str, Any]]
    worker_failures: list[dict[str, Any]]
    contradictions: list[dict[str, Any]]
    synthesizer: dict[str, Any]
    route: str  # "orchestrator" | "end"
