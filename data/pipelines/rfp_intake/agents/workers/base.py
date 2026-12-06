"""Shared department worker: scoped Markdown extract + metadata only.

Never invents volumes, budgets, or other figures. Missing facts go in
``open_questions``. Raw PDF bytes are never passed to the model.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ...constants import (
    DEPARTMENTS,
    WORKER_MAX_ATTEMPTS,
    WORKER_RETRY_DELAY_SECONDS,
    assert_department_id,
    suggested_contact_for,
)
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
    dept = DEPARTMENTS[department_id]
    contact = suggested_contact_for(department_id)
    return (
        f"You are the Brasaland {department_id} department worker "
        f"({dept.name}). Focus: {dept.role} "
        "Analyze only the provided shared metadata and this department's "
        "extract — ignore other departments' concerns. "
        "Reply with one JSON object:\n"
        '{"department_id":"'
        + department_id
        + '","key_aspects":["..."],"open_questions":["..."],'
        '"suggested_contact_role":"'
        + contact
        + '"}\n'
        "Rules: department_id must be exactly that id. "
        "key_aspects are facts grounded in the extract/metadata. "
        "If a volume, budget, headcount, diner count, or date is absent, put a "
        "clear question in open_questions and NEVER invent the number. "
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
    user = "".join(user_parts)
    last_error: Exception | None = None
    raw: dict[str, Any] | None = None
    for attempt in range(1, WORKER_MAX_ATTEMPTS + 1):
        try:
            raw = call(system=_system_for(dept), user=user)
            break
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt >= WORKER_MAX_ATTEMPTS:
                raise WorkerSchemaError(
                    f"worker model call failed ({dept}) after "
                    f"{WORKER_MAX_ATTEMPTS} attempts: {exc}"
                ) from exc
            time.sleep(WORKER_RETRY_DELAY_SECONDS * attempt)
    if raw is None:
        raise WorkerSchemaError(
            f"worker model call failed ({dept}): {last_error}"
        )
    try:
        result = WorkerResult.model_validate(raw)
    except ValidationError as exc:
        raise WorkerSchemaError(f"worker schema violation ({dept}): {exc}") from exc
    if result.department_id != dept:
        raise WorkerSchemaError(
            f"worker returned department_id {result.department_id!r}, expected {dept!r}"
        )
    # Always pin contact to BRIEFING owner (model must not invent contacts).
    result = result.model_copy(
        update={"suggested_contact_role": suggested_contact_for(dept)}
    )
    return result
