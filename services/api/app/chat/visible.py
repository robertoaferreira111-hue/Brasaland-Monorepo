"""Turn a chat reply into manager-visible text.

parse_model_output stays unchanged. When the evaluation answer is not a
string, that parser keeps the raw body. The chat layer extracts readable
answer text here and never forwards memory_action or proposal fields.
"""

from __future__ import annotations

import json
from typing import Any

_EVAL_KEYS = frozenset({"memory_action", "proposal", "proposal_id"})


def readable_chat_answer(text: str) -> str:
    """Return the text a manager should see for one assistant reply."""
    if not isinstance(text, str) or not text.strip():
        return ""
    payload = _json_object(text)
    if payload is None:
        return text
    if "answer" not in payload and not (_EVAL_KEYS & payload.keys()):
        return text
    if "answer" not in payload:
        return ""
    return _render_value(payload.get("answer"))


def _json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    if not stripped.startswith("{"):
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _render_value(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if value is None:
        return ""
    if isinstance(value, list):
        parts = [_render_value(item) for item in value]
        return "\n".join(part for part in parts if part)
    if isinstance(value, dict):
        lines: list[str] = []
        for key, item in value.items():
            if key in _EVAL_KEYS:
                continue
            rendered = _render_value(item)
            if not rendered:
                continue
            if isinstance(item, str):
                lines.append(rendered)
            else:
                lines.append(f"{key}: {rendered}")
        return "\n".join(lines)
    return str(value).strip()
