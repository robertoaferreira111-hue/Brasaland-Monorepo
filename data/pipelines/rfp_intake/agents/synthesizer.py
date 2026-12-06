"""Synthesizer: Sales-facing summary after department workers finish.

Produces ``synthesizer_summary`` / ``synthesizer_payload`` for the Part 1 →
Part 2 routing handoff. Does not invent figures; relies on worker
``key_aspects`` / ``open_questions``.
"""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..constants import DEPARTMENT_IDS, assert_department_id
from ..llm import chat_json

ChatFn = Callable[..., dict[str, Any]]

ROUTING_NEXT_PART2 = "proposal_generation_queue"

_DEPT_ALIASES = {
    "marketing": "marketing",
    "operations": "operaciones",
    "operaciones": "operaciones",
    "procurement": "procurement",
    "training": "training",
    "restaurant operations": "operaciones",
    "procurement and suppliers": "procurement",
    "marketing and digital experience": "marketing",
    "training and quality standards": "training",
}


def normalize_department_id(value: str) -> str:
    """Map common model labels onto BRIEFING department ids."""
    raw = (value or "").strip()
    key = raw.casefold()
    if raw in DEPARTMENT_IDS:
        return raw
    if key in _DEPT_ALIASES:
        return _DEPT_ALIASES[key]
    for alias, dept in _DEPT_ALIASES.items():
        if alias in key or key in alias:
            return dept
    return assert_department_id(raw)


class DepartmentSynth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    department: str
    needs: list[str] = Field(default_factory=list)
    contact: str = Field(min_length=1)

    @field_validator("department", mode="before")
    @classmethod
    def _dept(cls, value: str) -> str:
        return normalize_department_id(str(value))


class SynthesizerResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)
    by_department: list[DepartmentSynth] = Field(min_length=1)
    readability_estimate: str = Field(min_length=1)
    routing_next: str = Field(min_length=1)


class SynthesizerSchemaError(ValueError):
    """Synthesizer model response failed validation."""


_SYSTEM = (
    "You are the Brasaland RFP synthesizer writing a Sales-facing brief. "
    "Reply with one JSON object only:\n"
    '{"summary":"...","by_department":[{"department":"...","needs":["..."],'
    '"contact":"..."}],"readability_estimate":"...","routing_next":'
    f'"{ROUTING_NEXT_PART2}"}}\n'
    "Use only the provided metadata and worker outputs. Never invent volumes "
    "or budgets. Prefer open_questions as needs when figures are missing. "
    f'routing_next must be "{ROUTING_NEXT_PART2}".'
)


def synthesize(
    *,
    metadata: dict[str, Any],
    worker_results: list[dict[str, Any]],
    readability_scores: dict[str, Any] | None = None,
    chat: ChatFn | None = None,
) -> SynthesizerResult:
    """Build the Part 1 synthesizer payload from worker outputs."""
    if not worker_results:
        raise SynthesizerSchemaError("synthesizer requires at least one worker result")
    user = (
        f"# Metadata\n{metadata}\n\n"
        f"# Readability scores\n{readability_scores}\n\n"
        f"# Worker results\n{worker_results}\n"
    )
    call = chat or chat_json
    try:
        raw = call(system=_SYSTEM, user=user)
    except Exception as exc:  # noqa: BLE001
        raise SynthesizerSchemaError(f"synthesizer model call failed: {exc}") from exc
    try:
        result = SynthesizerResult.model_validate(raw)
    except ValidationError as exc:
        raise SynthesizerSchemaError(f"synthesizer schema violation: {exc}") from exc
    if result.routing_next != ROUTING_NEXT_PART2:
        result = result.model_copy(update={"routing_next": ROUTING_NEXT_PART2})
    return result


def routing_payload(
    *,
    ticket_id: UUID,
    result: SynthesizerResult,
    departments_needed: list[str] | None = None,
    worker_failures: list[dict[str, Any]] | None = None,
    contradictions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Idempotent Part 2 handoff body stored on the ticket."""
    return {
        "ticket_id": str(ticket_id),
        "routing_next": result.routing_next,
        "summary": result.summary,
        "by_department": [row.model_dump() for row in result.by_department],
        "readability_estimate": result.readability_estimate,
        "departments_needed": list(departments_needed or []),
        "part1_status": "intake_complete",
        "worker_failures": list(worker_failures or []),
        "contradictions": list(contradictions or []),
    }
