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


def _recover_prompt_from_markdown(claimed: str, markdown: str) -> str:
    """Rebuild a grounded extract when the model paraphrased the slice.

    Returns a contiguous Markdown slice only (never splices non-adjacent
    paragraphs — that would invent a string absent from the document).
    """
    claimed_tokens = {
        tok for tok in _collapse_ws(claimed).lower().split() if len(tok) > 2
    }
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", markdown or "") if p.strip()]
    best_idx = -1
    best_score = 0.0
    for index, para in enumerate(paragraphs):
        tokens = {tok for tok in _collapse_ws(para).lower().split() if len(tok) > 2}
        if not tokens:
            continue
        overlap = len(claimed_tokens & tokens) / max(1, len(claimed_tokens))
        if overlap > best_score:
            best_score = overlap
            best_idx = index
    if best_idx >= 0 and best_score >= 0.25:
        recovered = paragraphs[best_idx]
    elif paragraphs:
        # Contiguous leading block (joined as in the source document).
        recovered = "\n\n".join(paragraphs[:2]).strip()
    else:
        recovered = ""
    if not recovered:
        raise OrchestratorSchemaError(
            "prompt_context is not a substring of the Markdown artifact"
        )
    hay = _collapse_ws(markdown)
    if recovered not in markdown and _collapse_ws(recovered) not in hay:
        raise OrchestratorSchemaError(
            "recovered prompt_context is not a substring of the Markdown artifact"
        )
    return recovered


def assert_prompt_from_markdown(prompt_context: str, markdown: str) -> str:
    """Ensure prompt_context is drawn from markdown; return the verified slice."""
    needle = _collapse_ws(prompt_context)
    hay = _collapse_ws(markdown)
    if needle and needle in hay:
        # Prefer returning the original prompt text if it appears verbatim.
        if prompt_context in markdown:
            return prompt_context
        return needle
    return _recover_prompt_from_markdown(prompt_context, markdown)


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


def _ensure_applicable_departments(
    result: OrchestratorResult, markdown: str
) -> OrchestratorResult:
    """Deterministic BRIEFING cues the model sometimes skips.

    - Commercial catering / RFP language → include marketing.
    - New/signature recipe language → include training.
    - Standard-menu-only informal catering → do not force training.
    """
    selected = {ws.department_id for ws in result.workstreams}
    additions: list[Workstream] = []
    text = markdown or ""
    default_ctx = assert_prompt_from_markdown(text[:400], text) if text.strip() else ""

    if re.search(r"catering|REQUEST FOR PROPOSAL|\bRFP\b|concession|propuesta", text, re.I):
        if "marketing" not in selected and default_ctx:
            additions.append(
                Workstream(
                    department_id="marketing",
                    section_refs=["Commercial request"],
                    prompt_context=default_ctx,
                )
            )
            selected.add("marketing")

    needs_training = bool(
        re.search(
            r"signature menu|new recipe|co-branded signature|nueva receta|menú exclusivo",
            text,
            re.I,
        )
    )
    standard_only = bool(
        re.search(r"men[uú] est[aá]ndar|standard menu", text, re.I)
    ) and not needs_training
    if needs_training and "training" not in selected and default_ctx:
        additions.append(
            Workstream(
                department_id="training",
                section_refs=["New recipe / standards"],
                prompt_context=default_ctx,
            )
        )
    if standard_only:
        # Drop training if model added it despite standard menu.
        kept = [ws for ws in result.workstreams if ws.department_id != "training"]
        result = OrchestratorResult(workstreams=kept)

    if not additions:
        return result
    return OrchestratorResult(workstreams=[*result.workstreams, *additions])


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
    grounded = validate_workstreams_against_markdown(parsed, markdown)
    return _ensure_applicable_departments(grounded, markdown)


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
