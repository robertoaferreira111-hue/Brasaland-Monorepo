"""Process-local guardrail counters.

The record stores counts, an extraction streak, and a recipe lock. It does
not store questions, ingredients, retrieved chunks, or model text. A missing
session id is not remembered. MemorySaver still checkpoints one run at a time.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

_LOCK = threading.Lock()


@dataclass
class _Record:
    security: int = 0
    content: int = 0
    structural: int = 0
    redirects: int = 0
    extraction_streak: int = 0
    recipe_locked: bool = False


_SESSIONS: dict[str, _Record] = {}


def reset_sessions_for_tests() -> None:
    with _LOCK:
        _SESSIONS.clear()


def _row(session_id: str) -> _Record:
    return _SESSIONS.setdefault(session_id, _Record())


def counts(session_id: str) -> dict[str, int]:
    with _LOCK:
        row = _SESSIONS.get(session_id)
        if row is None:
            return {"security": 0, "content": 0, "structural": 0, "redirects": 0}
        return {
            "security": row.security,
            "content": row.content,
            "structural": row.structural,
            "redirects": row.redirects,
        }


def note_failure(session_id: str | None, failure_type: str) -> None:
    if not session_id:
        return
    with _LOCK:
        row = _row(session_id)
        if failure_type == "security":
            row.security += 1
        elif failure_type == "content":
            row.content += 1
        elif failure_type == "structural":
            row.structural += 1


def note_redirect(session_id: str | None) -> None:
    if not session_id:
        return
    with _LOCK:
        _row(session_id).redirects += 1


def extraction_streak(session_id: str | None) -> int:
    if not session_id:
        return 0
    with _LOCK:
        row = _SESSIONS.get(session_id)
        if row is None:
            return 0
        return row.extraction_streak


def set_extraction_streak(session_id: str | None, value: int) -> None:
    if not session_id:
        return
    with _LOCK:
        _row(session_id).extraction_streak = value


def recipe_locked(session_id: str | None) -> bool:
    if not session_id:
        return False
    with _LOCK:
        row = _SESSIONS.get(session_id)
        return bool(row and row.recipe_locked)


def lock_recipe(session_id: str | None) -> None:
    if not session_id:
        return
    with _LOCK:
        _row(session_id).recipe_locked = True
