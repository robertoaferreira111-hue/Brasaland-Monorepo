"""Keep retrieved and tool text in the user channel.

The system string is chosen by the caller. This module only wraps data.
"""

from __future__ import annotations

from dataclasses import dataclass

OPEN_TAG = "<untrusted_source>"
CLOSE_TAG = "</untrusted_source>"


def isolate_text(text: str) -> str:
    body = text if isinstance(text, str) else ""
    return f"{OPEN_TAG}\n{body}\n{CLOSE_TAG}"


def isolate_retrieved(context: list[dict]) -> list[dict]:
    """Copy each chunk and wrap its text. Source and section stay put."""
    isolated: list[dict] = []
    for item in context:
        copied = dict(item)
        copied["text"] = isolate_text(str(copied.get("text", "")))
        isolated.append(copied)
    return isolated


def isolate_tool_payload(payload: str) -> str:
    """Wrap an MCP payload before it is placed in a user message."""
    return isolate_text(payload)


@dataclass(frozen=True)
class ModelBoundary:
    """The only two roles the agent may send to the generation model."""

    system: str
    user: str
    retrieved: list[dict]


def model_boundary(
    *,
    system: str,
    question: str,
    retrieved: list[dict],
    tool_text: str | None,
) -> ModelBoundary:
    """Build the user-channel payload. system is returned unchanged."""
    chunks = [dict(item) for item in retrieved]
    if tool_text:
        chunks.append(
            {
                "source_document": "mcp-tool",
                "section": "untrusted",
                "text": tool_text,
            }
        )
    wrapped = isolate_retrieved(chunks)
    user_parts = [question]
    for item in wrapped:
        user_parts.append(str(item.get("text", "")))
    return ModelBoundary(system=system, user="\n\n".join(user_parts), retrieved=wrapped)
