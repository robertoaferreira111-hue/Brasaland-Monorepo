"""Structured guardrail events on the agent logger."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from services.agent.harness.session import note_failure, note_redirect

logger = logging.getLogger("brasaland.agent.guardrails")
logger.setLevel(logging.INFO)

_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_PREVIEW_LIMIT = 80


def preview(message: str) -> str:
    """Short single-line preview. Emails are removed. The text is capped."""
    text = " ".join(message.split())
    text = _EMAIL.sub("[redacted]", text)
    if len(text) > _PREVIEW_LIMIT:
        return text[: _PREVIEW_LIMIT - 3] + "..."
    return text


def emit(
    *,
    guardrail: str,
    failure_type: str,
    action: str,
    message: str,
    session_id: str | None,
) -> None:
    """Log one event and update the session summary.

    action is block or redirect. A redirect increments redirects and does not
    also increment content. The preview is the caller message, not a retrieved
    document or a model answer.
    """
    payload = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "guardrail": guardrail,
        "failure_type": failure_type,
        "action": action,
        "message_preview": preview(message),
        "session_id": session_id,
    }
    logger.info(json.dumps(payload, ensure_ascii=True))
    if action == "redirect":
        note_redirect(session_id)
        return
    note_failure(session_id, failure_type)
