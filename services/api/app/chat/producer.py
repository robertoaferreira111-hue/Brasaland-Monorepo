"""Test-only fake producer helpers.

Phase 1 does not call the support agent. Tests publish token_chunk and
completion events through these helpers so pub/sub and snapshots can be
proven without a model.
"""

from __future__ import annotations

from app.chat.bus import bus
from app.chat.store import store


def start_fake_reply(session_id: str) -> str:
    message, _seq = store.start_assistant_message(session_id)
    return message.message_id


def publish_token_chunk(session_id: str, message_id: str, token: str, sequence: int) -> None:
    _message, seq = store.append_assistant_token(session_id, message_id, token)
    bus.publish(
        session_id,
        {
            "event": "token_chunk",
            "data": {
                "session_id": session_id,
                "token": token,
                "sequence": sequence,
            },
            "_seq": seq,
        },
    )


def complete_fake_reply(session_id: str, message_id: str) -> None:
    _message, seq = store.finish_assistant_message(
        session_id, message_id, interrupted=False
    )
    bus.publish(
        session_id,
        {
            "event": "generation_completed",
            "data": {"session_id": session_id, "message_id": message_id},
            "_seq": seq,
        },
    )


def interrupt_fake_reply(session_id: str, message_id: str) -> None:
    _message, seq = store.finish_assistant_message(
        session_id, message_id, interrupted=True
    )
    bus.publish(
        session_id,
        {
            "event": "generation_interrupted",
            "data": {
                "session_id": session_id,
                "message_id": message_id,
                "status": "interrupted",
            },
            "_seq": seq,
        },
    )
