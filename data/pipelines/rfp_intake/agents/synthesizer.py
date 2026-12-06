"""Synthesizer: Marketing-facing summary after department workers finish.

Produces ``synthesizer_summary`` / ``synthesizer_payload`` for the Part 1 →
Part 2 routing handoff. Does not invent figures; relies on worker
``key_aspects`` / ``open_questions``. Cross-worker contradictions are
surfaced, never resolved here.
"""

from __future__ import annotations

from typing import Any, Callable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..constants import (
    CLASSIFIER_BORDERLINE_CONFIDENCE,
    DEPARTMENT_IDS,
    assert_department_id,
)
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
    open_questions: list[str] = Field(default_factory=list)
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
    contradictions: list[dict[str, Any]] = Field(default_factory=list)
    low_classifier_confidence: bool = False


class SynthesizerSchemaError(ValueError):
    """Synthesizer model response failed validation."""


_SYSTEM = (
    "You are the Brasaland RFP synthesizer writing a Marketing-facing brief "
    "(Camila Ospina owns the ticket). Reply with one JSON object only:\n"
    '{"summary":"...","by_department":[{"department":"...","needs":["..."],'
    '"open_questions":["..."],"contact":"..."}],"readability_estimate":"...",'
    f'"routing_next":"{ROUTING_NEXT_PART2}"}}\n'
    "summary must name the client and deadline when present in metadata. "
    "Use only the provided metadata and worker outputs. Never invent volumes "
    "or budgets. Prefer worker open_questions when figures are missing. "
    f'routing_next must be "{ROUTING_NEXT_PART2}". Do not resolve contradictions.'
)


def _enrich_from_workers(
    result: SynthesizerResult,
    worker_results: list[dict[str, Any]],
    *,
    contradictions: list[dict[str, Any]],
    low_classifier_confidence: bool,
) -> SynthesizerResult:
    by_worker = {
        str(row.get("department_id")): row for row in worker_results
    }
    enriched: list[DepartmentSynth] = []
    for row in result.by_department:
        worker = by_worker.get(row.department) or {}
        open_qs = list(row.open_questions or []) or list(
            worker.get("open_questions") or []
        )
        enriched.append(
            row.model_copy(
                update={
                    "open_questions": open_qs,
                    "contact": row.contact,
                }
            )
        )
    return result.model_copy(
        update={
            "by_department": enriched,
            "contradictions": list(contradictions),
            "low_classifier_confidence": low_classifier_confidence,
            "routing_next": ROUTING_NEXT_PART2,
        }
    )


def synthesize(
    *,
    metadata: dict[str, Any],
    worker_results: list[dict[str, Any]],
    readability_scores: dict[str, Any] | None = None,
    contradictions: list[dict[str, Any]] | None = None,
    chat: ChatFn | None = None,
) -> SynthesizerResult:
    """Build the Part 1 synthesizer payload from worker outputs."""
    if not worker_results:
        raise SynthesizerSchemaError("synthesizer requires at least one worker result")
    confidence = metadata.get("classifier_confidence")
    try:
        conf_val = float(confidence) if confidence is not None else None
    except (TypeError, ValueError):
        conf_val = None
    low_conf = (
        conf_val is not None and conf_val < CLASSIFIER_BORDERLINE_CONFIDENCE
    )
    user = (
        f"# Metadata\n{metadata}\n\n"
        f"# Readability scores\n{readability_scores}\n\n"
        f"# Worker results\n{worker_results}\n\n"
        f"# Surfaced contradictions (do not resolve)\n{contradictions or []}\n"
    )
    call = chat or chat_json
    try:
        raw = call(system=_SYSTEM, user=user)
    except Exception as exc:  # noqa: BLE001
        raise SynthesizerSchemaError(f"synthesizer model call failed: {exc}") from exc
    # Model may omit enrichment fields we add ourselves.
    if isinstance(raw, dict):
        raw = {
            k: v
            for k, v in raw.items()
            if k
            in {
                "summary",
                "by_department",
                "readability_estimate",
                "routing_next",
            }
        }
        for row in raw.get("by_department") or []:
            if isinstance(row, dict):
                row.setdefault("open_questions", [])
    try:
        result = SynthesizerResult.model_validate(raw)
    except ValidationError as exc:
        raise SynthesizerSchemaError(f"synthesizer schema violation: {exc}") from exc
    return _enrich_from_workers(
        result,
        worker_results,
        contradictions=list(contradictions or []),
        low_classifier_confidence=low_conf,
    )


def routing_payload(
    *,
    ticket_id: UUID,
    result: SynthesizerResult,
    departments_needed: list[str] | None = None,
    classifier_confidence: float | None = None,
    contradictions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Idempotent Part 2 handoff body stored on the ticket."""
    conf = classifier_confidence
    low_conf = (
        conf is not None and float(conf) < CLASSIFIER_BORDERLINE_CONFIDENCE
    ) or result.low_classifier_confidence
    return {
        "ticket_id": str(ticket_id),
        "routing_next": result.routing_next or ROUTING_NEXT_PART2,
        "summary": result.summary,
        "by_department": [row.model_dump() for row in result.by_department],
        "readability_estimate": result.readability_estimate,
        "departments_needed": list(departments_needed or []),
        "part1_status": "intake_complete",
        "contradictions": list(
            contradictions if contradictions is not None else result.contradictions
        ),
        "low_classifier_confidence": bool(low_conf),
        "classifier_confidence": conf,
        "classifier_borderline_threshold": CLASSIFIER_BORDERLINE_CONFIDENCE,
    }
