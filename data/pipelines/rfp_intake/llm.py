"""Shared OpenAI-compatible chat/completions helper for RFP intake agents.

Follows the Milestone 8 urllib pattern in ``data/pipelines/rag.py``. Never
accepts raw PDF bytes — callers pass Markdown (and optional metadata JSON).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any


class LlmConfigError(RuntimeError):
    """Raised when generation env is incomplete."""


class LlmResponseError(RuntimeError):
    """Raised when the model response cannot be parsed as JSON."""


def generation_configured() -> bool:
    generation = os.getenv("GENERATION_MODEL", "").strip()
    embedding = os.getenv("EMBEDDING_MODEL", "").strip()
    base = os.getenv("GENERATION_BASE_URL", "").strip() or os.getenv(
        "EMBEDDING_BASE_URL", ""
    ).strip()
    key = os.getenv("GENERATION_API_KEY", "").strip() or os.getenv(
        "EMBEDDING_API_KEY", ""
    ).strip()
    return bool(generation and embedding and generation != embedding and base and key)


def chat_json(
    *,
    system: str,
    user: str,
    temperature: float = 0,
    timeout: int = 60,
) -> dict[str, Any]:
    """Call chat/completions and return a parsed JSON object."""
    if not generation_configured():
        raise LlmConfigError(
            "GENERATION_MODEL / EMBEDDING_MODEL / base URL / API key not configured"
        )
    generation = os.environ["GENERATION_MODEL"].strip()
    base = (
        os.getenv("GENERATION_BASE_URL", "").strip()
        or os.environ["EMBEDDING_BASE_URL"].strip()
    )
    key = (
        os.getenv("GENERATION_API_KEY", "").strip()
        or os.environ["EMBEDDING_API_KEY"].strip()
    )
    request = urllib.request.Request(
        f"{base.rstrip('/')}/chat/completions",
        data=json.dumps(
            {
                "model": generation,
                "temperature": temperature,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
        ).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        raise LlmResponseError(f"HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise LlmResponseError(f"URL error: {exc.reason}") from exc

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmResponseError("unexpected chat/completions payload shape") from exc
    if not isinstance(content, str) or not content.strip():
        raise LlmResponseError("empty model content")
    raw = content.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LlmResponseError("model content was not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise LlmResponseError("model JSON was not an object")
    return parsed
