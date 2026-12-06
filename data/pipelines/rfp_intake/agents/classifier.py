"""Classifier node: hard gate for Brasaland RFP vs non-RFP.

Borderline policy: when ``is_rfp`` is true, the ticket proceeds even if
confidence is low. Discarding a real opportunity costs more than briefly
analyzing a weak document; only an explicit ``is_rfp: false`` discards.
Invalid / schema-violating model output is never treated as pass or discard —
callers surface it as a pipeline failure (status stays ``analyzing``).
"""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..constants import DEPARTMENT_IDS, assert_department_id
from ..llm import chat_json

ChatFn = Callable[..., dict[str, Any]]


class ClassifierResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_rfp: bool
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(min_length=1)
    detected_departments: list[str] = Field(default_factory=list)

    @field_validator("detected_departments")
    @classmethod
    def _depts(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            assert_department_id(item)
            if item not in out:
                out.append(item)
        return out


class ClassifierSchemaError(ValueError):
    """Model response failed ClassifierResult validation."""


_SYSTEM = (
    "You classify whether a Markdown document is a Brasaland catering / F&B RFP "
    "or partnership request. Reply with one JSON object only:\n"
    '{"is_rfp": bool, "confidence": 0..1, "reason": string, '
    '"detected_departments": ["marketing"|"operaciones"|"procurement"|"training"]}\n'
    "A franchise curiosity question without commercial scope is NOT an RFP. "
    "Informal emails that request catering volume, location, and a decision window "
    "ARE RFPs. detected_departments is a hint only; use only the four ids above. "
    "Never invent figures. Never read PDF bytes."
)


def classify_document(
    markdown: str,
    metadata: dict[str, Any] | None = None,
    *,
    chat: ChatFn | None = None,
) -> ClassifierResult:
    """Return schema-validated classifier output from Markdown (+ metadata)."""
    if not (markdown or "").strip():
        raise ClassifierSchemaError("classifier requires non-empty Markdown")
    user_parts = ["# Markdown\n", markdown[:14000]]
    if metadata:
        user_parts.extend(["\n\n# Persisted metadata\n", str(metadata)])
    call = chat or chat_json
    try:
        raw = call(system=_SYSTEM, user="".join(user_parts))
    except Exception as exc:  # noqa: BLE001 — wrap transport/config errors
        raise ClassifierSchemaError(f"classifier model call failed: {exc}") from exc
    try:
        return ClassifierResult.model_validate(raw)
    except ValidationError as exc:
        raise ClassifierSchemaError(f"classifier schema violation: {exc}") from exc


def departments_hint_only(result: ClassifierResult) -> list[str]:
    """Return detected departments restricted to the BRIEFING set."""
    return [d for d in result.detected_departments if d in DEPARTMENT_IDS]
