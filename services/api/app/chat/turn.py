"""Run one manager-support turn for a chat session and publish guarded tokens."""

from __future__ import annotations

import logging
import threading
from typing import Any

import data.pipelines.rag as rag
from app.chat.bus import bus
from app.chat.holdback import GuardBlocked, Holdback
from app.chat.store import store

logger = logging.getLogger("brasaland.chat")

_SAFE_PROVIDER_ERROR = "The reply could not be generated."
_BUSY = "A reply is already being generated for this session."

_lock = threading.Lock()
_running: set[str] = set()
_handles: dict[str, Any] = {}


def generation_running(session_id: str) -> bool:
    with _lock:
        return session_id in _running


def cancel_generation(session_id: str) -> None:
    """Close the provider connection for this session. Interrupt UX is later."""
    with _lock:
        handle = _handles.get(session_id)
    if handle is not None:
        handle.cancel()


def start_turn(session_id: str, question: str) -> None:
    with _lock:
        if session_id in _running:
            bus.publish(
                session_id,
                {
                    "event": "error",
                    "data": {
                        "session_id": session_id,
                        "code": "generation_in_progress",
                        "message": _BUSY,
                    },
                },
            )
            return
        _running.add(session_id)
    thread = threading.Thread(
        target=_run_turn,
        args=(session_id, question),
        name=f"chat-turn-{session_id}",
        daemon=True,
    )
    thread.start()


def _publish_token(session_id: str, message_id: str, token: str, sequence: int) -> None:
    _message, seq = store.append_assistant_token(session_id, message_id, token)
    bus.publish(
        session_id,
        {
            "event": "token_chunk",
            "data": {"session_id": session_id, "token": token, "sequence": sequence},
            "_seq": seq,
        },
    )


def _run_turn(session_id: str, question: str) -> None:
    from services.agent.chat_stream import (
        bind_stream_handle,
        enable_chat_stream,
        reset_chat_stream,
        reset_stream_handle,
    )
    from services.agent.graph import agent_graph
    from services.agent.tracing import invoke_config, new_trace_id

    message, _seq = store.start_assistant_message(session_id)
    message_id = message.message_id
    holdback = Holdback()
    sequence = 0
    token = enable_chat_stream()
    handle = rag.StreamHandle()
    handle_token = bind_stream_handle(handle)
    with _lock:
        _handles[session_id] = handle
    config = invoke_config(new_trace_id())
    config["configurable"]["chat_stream"] = True
    final_answer = ""
    graph_error = ""
    try:
        payload = {"question": question, "session_id": session_id}
        for item in agent_graph.stream(
            payload, config, stream_mode=["custom", "values"]
        ):
            mode, data = item if isinstance(item, tuple) else ("custom", item)
            if mode == "custom" and isinstance(data, dict) and data.get("kind") == "delta":
                released = holdback.push(str(data.get("text") or ""))
                if released:
                    sequence += 1
                    _publish_token(session_id, message_id, released, sequence)
            elif mode == "values" and isinstance(data, dict):
                answer = data.get("final_answer") or data.get("answer")
                if isinstance(answer, str) and answer.strip():
                    final_answer = answer
                err = data.get("error")
                if isinstance(err, str) and err.strip():
                    graph_error = err
        if graph_error and not (isinstance(final_answer, str) and final_answer.strip()):
            raise RuntimeError("generation failed")
        leftover = holdback.finish()
        if leftover:
            sequence += 1
            _publish_token(session_id, message_id, leftover, sequence)
        stored = holdback.released
        if final_answer and final_answer != stored:
            from services.agent.harness.output_guards import review_output

            checked = review_output(final_answer)
            if checked.replaced and checked.guardrail in {
                "output_format",
                "output_leak",
                "output_sensitive",
            }:
                raise GuardBlocked(checked.text)
            if not stored:
                # Non-streaming reply: refusals, tool answers, fallbacks.
                text = checked.text
                if text:
                    sequence += 1
                    _publish_token(session_id, message_id, text, sequence)
                    stored = text
            else:
                store.set_assistant_content(session_id, message_id, checked.text)
                stored = checked.text
        if not stored and final_answer:
            store.set_assistant_content(session_id, message_id, final_answer)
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
    except GuardBlocked as blocked:
        store.set_assistant_content(session_id, message_id, blocked.refusal)
        store.finish_assistant_message(session_id, message_id, interrupted=False)
        bus.publish(
            session_id,
            {
                "event": "error",
                "data": {
                    "session_id": session_id,
                    "code": "output_blocked",
                    "message": blocked.refusal,
                },
            },
        )
    except Exception:
        logger.info("chat generation failed session=%s", session_id)
        store.finish_assistant_message(session_id, message_id, interrupted=False)
        bus.publish(
            session_id,
            {
                "event": "error",
                "data": {
                    "session_id": session_id,
                    "code": "generation_failed",
                    "message": _SAFE_PROVIDER_ERROR,
                },
            },
        )
    finally:
        reset_stream_handle(handle_token)
        reset_chat_stream(token)
        with _lock:
            _running.discard(session_id)
            _handles.pop(session_id, None)
