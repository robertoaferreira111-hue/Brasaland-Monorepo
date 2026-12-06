"""Orchestrator node: authoritative department workstreams.

The classifier's ``detected_departments`` is a hint only. The orchestrator
decides which departments run. Disagreement is recorded in ``routing_notes``
by the graph persistence layer (classifier hint vs orchestrator selection).

Every ``prompt_context`` slice must be drawn from the Markdown body
(substring after whitespace normalization). Generated prose is rejected.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..constants import assert_department_id, suggested_contact_for
from ..llm import chat_json

ChatFn = Callable[..., dict[str, Any]]


class Workstream(BaseModel):
    model_config = ConfigDict(extra="forbid")

    department_id: str
    section_refs: list[str] = Field(default_factory=list)
    prompt_context: str = Field(min_length=1)

    @field_validator("department_id")
    @classmethod
    def _dept(cls, value: str) -> str:
        return assert_department_id(value)


class OrchestratorResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workstreams: list[Workstream] = Field(min_length=1)

    @field_validator("workstreams")
    @classmethod
    def _unique_depts(cls, value: list[Workstream]) -> list[Workstream]:
        seen: set[str] = set()
        for ws in value:
            if ws.department_id in seen:
                raise ValueError(
                    f"duplicate department_id in workstreams: {ws.department_id}"
                )
            seen.add(ws.department_id)
        return value


class OrchestratorSchemaError(ValueError):
    """Model response failed OrchestratorResult or provenance checks."""


_SYSTEM = (
    "You are the Brasaland RFP orchestrator. Given Markdown and metadata, decide "
    "which of marketing, operaciones, procurement, training apply. Reply JSON only:\n"
    '{"workstreams":[{"department_id":"...","section_refs":["..."],'
    '"prompt_context":"..."}]}\n'
    "Rules: department_id must be one of the four BRIEFING ids. Include a "
    "department only when the document supports it. For standard-menu catering "
    "without a new recipe, omit training. prompt_context MUST be a verbatim "
    "excerpt copied from the Markdown (not paraphrased). section_refs name the "
    "headings or topics those excerpts cover. Never invent volumes or figures."
)


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def assert_prompt_from_markdown(prompt_context: str, markdown: str) -> str:
    """Ensure prompt_context is drawn from markdown; return the verified slice."""
    needle = _collapse_ws(prompt_context)
    hay = _collapse_ws(markdown)
    if not needle or needle not in hay:
        raise OrchestratorSchemaError(
            "prompt_context is not a substring of the Markdown artifact"
        )
    # Prefer returning the original prompt text if it appears verbatim.
    if prompt_context in markdown:
        return prompt_context
    return needle


def validate_workstreams_against_markdown(
    result: OrchestratorResult, markdown: str
) -> OrchestratorResult:
    fixed: list[Workstream] = []
    for ws in result.workstreams:
        ctx = assert_prompt_from_markdown(ws.prompt_context, markdown)
        fixed.append(
            Workstream(
                department_id=ws.department_id,
                section_refs=list(ws.section_refs),
                prompt_context=ctx,
            )
        )
    return OrchestratorResult(workstreams=fixed)


def orchestrate(
    markdown: str,
    metadata: dict[str, Any] | None = None,
    *,
    classifier_hint: list[str] | None = None,
    chat: ChatFn | None = None,
) -> OrchestratorResult:
    """Return schema-validated workstreams with Markdown-provenanced context."""
    if not (markdown or "").strip():
        raise OrchestratorSchemaError("orchestrator requires non-empty Markdown")
    user_parts = ["# Markdown\n", markdown[:14000]]
    if metadata:
        user_parts.extend(["\n\n# Persisted metadata\n", str(metadata)])
    if classifier_hint:
        user_parts.extend(
            [
                "\n\n# Classifier detected_departments hint (not authoritative)\n",
                str(classifier_hint),
            ]
        )
    call = chat or chat_json
    try:
        raw = call(system=_SYSTEM, user="".join(user_parts))
    except Exception as exc:  # noqa: BLE001
        raise OrchestratorSchemaError(f"orchestrator model call failed: {exc}") from exc
    try:
        parsed = OrchestratorResult.model_validate(raw)
    except ValidationError as exc:
        raise OrchestratorSchemaError(f"orchestrator schema violation: {exc}") from exc
    return validate_workstreams_against_markdown(parsed, markdown)


def disagreement_notes(
    classifier_hint: list[str] | None, selected: list[str]
) -> dict[str, Any]:
    """Record how classifier hint and orchestrator selection relate."""
    hint = list(classifier_hint or [])
    selected_sorted = list(selected)
    only_hint = sorted(set(hint) - set(selected_sorted))
    only_orch = sorted(set(selected_sorted) - set(hint))
    return {
        "classifier_detected_departments": hint,
        "orchestrator_departments": selected_sorted,
        "only_in_classifier_hint": only_hint,
        "only_in_orchestrator": only_orch,
        "policy": (
            "orchestrator is authoritative; classifier detected_departments is a hint"
        ),
        "suggested_contacts": {
            dept: suggested_contact_for(dept) for dept in selected_sorted
        },
    }
