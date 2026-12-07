"""Procurement department worker."""

from __future__ import annotations

from typing import Any, Callable

from .base import WorkerResult, run_department_worker

ChatFn = Callable[..., dict[str, Any]]


def run_procurement_worker(
    *,
    prompt_context: str,
    section_refs: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    chat: ChatFn | None = None,
) -> WorkerResult:
    return run_department_worker(
        department_id="procurement",
        prompt_context=prompt_context,
        section_refs=section_refs,
        metadata=metadata,
        chat=chat,
    )
