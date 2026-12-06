"""Shared department worker: scoped Markdown extract + metadata only.

Never invents volumes, budgets, or other figures. Missing facts go in
``open_questions``. Raw PDF bytes are never passed to the model.
"""

from __future__ import annotations

from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ...constants import assert_department_id, suggested_contact_for
from ...llm import chat_json

ChatFn = Callable[..., dict[str, Any]]


class WorkerResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    department_id: str
    key_aspects: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    suggested_contact_role: str = Field(min_length=1)

    @field_validator("department_id")
    @classmethod
    def _dept(cls, value: str) -> str:
        return assert_department_id(value)


class WorkerSchemaError(ValueError):
    """Worker model response failed validation."""


def _system_for(department_id: str) -> str:
    contact = suggested_contact_for(department_id)
    return (
        f"You are the Brasaland {department_id} department worker. "
        "Analyze only the provided shared metadata and department extract. "
        "Reply with one JSON object:\n"
        '{"department_id":"'
        + department_id
        + '","key_aspects":["..."],"open_questions":["..."],'
        '"suggested_contact_role":"'
        + contact
        + '"}\n'
        "Rules: department_id must be exactly that id. "
        "key_aspects are facts grounded in the extract/metadata. "
        "If a volume, budget, headcount, or other figure is absent, put a clear "
        "question in open_questions and NEVER invent the number. "
        "suggested_contact_role must match the BRIEFING owner line provided."
    )


def run_department_worker(
    *,
    department_id: str,
    prompt_context: str,
    section_refs: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    chat: ChatFn | None = None,
) -> WorkerResult:
    """Run one department worker against its scoped extract."""
    dept = assert_department_id(department_id)
    if not (prompt_context or "").strip():
        raise WorkerSchemaError(f"empty prompt_context for {dept}")
    user_parts = [
        f"# Department\n{dept}\n",
        f"# Section refs\n{list(section_refs or [])}\n",
        f"# Shared metadata\n{metadata or {}}\n",
        f"# Department extract (from Markdown)\n{prompt_context}\n",
    ]
    call = chat or chat_json
    try:
        raw = call(system=_system_for(dept), user="".join(user_parts))
    except Exception as exc:  # noqa: BLE001
        raise WorkerSchemaError(f"worker model call failed ({dept}): {exc}") from exc
    try:
        result = WorkerResult.model_validate(raw)
    except ValidationError as exc:
        raise WorkerSchemaError(f"worker schema violation ({dept}): {exc}") from exc
    if result.department_id != dept:
        raise WorkerSchemaError(
            f"worker returned department_id {result.department_id!r}, expected {dept!r}"
        )
    # Normalize contact to BRIEFING owner when model drifts.
    if not result.suggested_contact_role.strip():
        result = result.model_copy(
            update={"suggested_contact_role": suggested_contact_for(dept)}
        )
    return result
