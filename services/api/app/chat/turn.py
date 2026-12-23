"""Run one manager-support turn for a chat session and publish guarded tokens."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import data.pipelines.rag as rag
from app.chat.bus import bus
from app.chat.holdback import GuardBlocked, Holdback
from app.chat.store import store
from app.chat.visible import readable_chat_answer

logger = logging.getLogger("brasaland.chat")

_SAFE_PROVIDER_ERROR = "The reply could not be generated."
_BUSY = "A reply is already being generated for this session."

_lock = threading.Lock()
_publish_lock = threading.Lock()
_running: set[str] = set()
_handles: dict[str, Any] = {}
_turns: dict[str, "_Turn"] = {}
_parts: dict[str, list[str]] = {}


@dataclass
class _Turn:
    epoch: int
    message_id: str
    handle: Any
    cancel: threading.Event = field(default_factory=threading.Event)
    finished: bool = False


def generation_running(session_id: str) -> bool:
    with _lock:
        return session_id in _running


def combine_agent_input(parts: list[str]) -> str:
    """Build the agent question from the original text and later corrections."""
    cleaned = [part.strip() for part in parts if isinstance(part, str) and part.strip()]
    if not cleaned:
        return ""
    if len(cleaned) == 1:
        return cleaned[0]
    lines = [cleaned[0]]
    for part in cleaned[1:]:
        lines.append(f"The manager corrected that question: {part}")
    return "\n\n".join(lines)


def remember_user_text(session_id: str, text: str, *, reset: bool) -> str:
    with _lock:
        if reset or session_id not in _parts:
            _parts[session_id] = [text]
        else:
            _parts[session_id].append(text)
        parts = list(_parts[session_id])
    return combine_agent_input(parts)


def cancel_generation(session_id: str) -> None:
    """Close the provider connection for this session. Interrupt UX is later."""
    with _lock:
        handle = _handles.get(session_id)
        turn = _turns.get(session_id)
    if turn is not None:
        turn.cancel.set()
    if handle is not None:
        handle.cancel()


def reset_for_tests() -> None:
    with _lock:
        _running.clear()
        _handles.clear()
        _turns.clear()
        _parts.clear()


def start_turn(session_id: str, question: str) -> None:
    with _lock:
        if session_id in _running:
            busy = True
            epoch = 0
            message_id = ""
        else:
            busy = False
            epoch = (_turns[session_id].epoch + 1) if session_id in _turns else 1
            message, _seq = store.start_assistant_message(session_id)
            message_id = message.message_id
            handle = rag.StreamHandle()
            cancel = threading.Event()
            _turns[session_id] = _Turn(
                epoch=epoch,
                message_id=message_id,
                handle=handle,
                cancel=cancel,
            )
            _handles[session_id] = handle
            _running.add(session_id)
    if busy:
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
    thread = threading.Thread(
        target=_run_turn,
        args=(session_id, question, epoch),
        name=f"chat-turn-{session_id}-{epoch}",
        daemon=True,
    )
    thread.start()


def request_interrupt(
    session_id: str, new_input: str, interrupt_event: dict | None = None
) -> None:
    """Abort a running turn if one exists, then start the redirected turn."""
    combined = remember_user_text(session_id, new_input, reset=False)
    with _publish_lock:
        if interrupt_event is not None:
            bus.publish(session_id, interrupt_event)
        _abort_running_locked(session_id)
    start_turn(session_id, combined)


def _abort_running(session_id: str) -> bool:
    with _publish_lock:
        return _abort_running_locked(session_id)


def _abort_running_locked(session_id: str) -> bool:
    with _lock:
        turn = _turns.get(session_id)
        if turn is None or turn.finished or session_id not in _running:
            return False
        turn.cancel.set()
        turn.finished = True
        handle = turn.handle
        message_id = turn.message_id
        _running.discard(session_id)
        if _handles.get(session_id) is handle:
            _handles.pop(session_id, None)
    if handle is not None:
        handle.cancel()
    marked = store.interrupt_streaming_message(session_id, message_id)
    if marked is None:
        return False
    _message, seq = marked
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
    return True


def _publish_token(
    session_id: str, message_id: str, token: str, sequence: int, epoch: int
) -> bool:
    with _publish_lock:
        with _lock:
            turn = _turns.get(session_id)
            if (
                turn is None
                or turn.epoch != epoch
                or turn.cancel.is_set()
                or turn.finished
            ):
                return False
        _message, seq = store.append_assistant_token(session_id, message_id, token)
        bus.publish(
            session_id,
            {
                "event": "token_chunk",
                "data": {"session_id": session_id, "token": token, "sequence": sequence},
                "_seq": seq,
            },
        )
        return True


def _run_turn(session_id: str, question: str, epoch: int) -> None:
    from services.agent.chat_stream import (
        bind_cancel_event,
        bind_stream_handle,
        enable_chat_stream,
        reset_cancel_event,
        reset_chat_stream,
        reset_stream_handle,
    )
    from services.agent.graph import agent_graph
    from services.agent.tracing import invoke_config, new_trace_id

    with _lock:
        turn = _turns.get(session_id)
        if turn is None or turn.epoch != epoch:
            return
        message_id = turn.message_id
        handle = turn.handle
        cancel = turn.cancel
    holdback = Holdback()
    sequence = 0
    token = enable_chat_stream()
    handle_token = bind_stream_handle(handle)
    cancel_token = bind_cancel_event(cancel)
    config = invoke_config(new_trace_id())
    config["configurable"]["chat_stream"] = True
    final_answer = ""
    graph_error = ""
    try:
        if cancel.is_set():
            raise rag.GenerationCancelled("Generation cancelled")
        payload = {"question": question, "session_id": session_id}
        for item in agent_graph.stream(
            payload, config, stream_mode=["custom", "values"]
        ):
            if cancel.is_set():
                raise rag.GenerationCancelled("Generation cancelled")
            mode, data = item if isinstance(item, tuple) else ("custom", item)
            if mode == "custom" and isinstance(data, dict) and data.get("kind") == "delta":
                piece = str(data.get("text") or "")
                if "memory_action" in piece or '"proposal"' in piece:
                    continue
                released = holdback.push(piece)
                if released:
                    sequence += 1
                    _publish_token(session_id, message_id, released, sequence, epoch)
            elif mode == "values" and isinstance(data, dict):
                answer = data.get("final_answer") or data.get("answer")
                if isinstance(answer, str) and answer.strip():
                    final_answer = readable_chat_answer(answer)
                err = data.get("error")
                if isinstance(err, str) and err.strip():
                    graph_error = err
        if cancel.is_set():
            raise rag.GenerationCancelled("Generation cancelled")
        if graph_error and not (isinstance(final_answer, str) and final_answer.strip()):
            raise RuntimeError("generation failed")
        leftover = holdback.finish()
        if leftover and "memory_action" not in leftover and '"proposal"' not in leftover:
            sequence += 1
            _publish_token(session_id, message_id, leftover, sequence, epoch)
        stored = holdback.released
        if final_answer:
            final_answer = readable_chat_answer(final_answer)
        if final_answer and final_answer != stored:
            from services.agent.harness.output_guards import review_output

            checked = review_output(final_answer)
            if checked.replaced and checked.guardrail in {
                "output_format",
                "output_leak",
                "output_sensitive",
            }:
                raise GuardBlocked(checked.text)
            text = checked.text
            if text.startswith(stored):
                suffix = text[len(stored) :]
                if suffix:
                    sequence += 1
                    _publish_token(session_id, message_id, suffix, sequence, epoch)
                    stored = text
            elif not stored:
                if text:
                    sequence += 1
                    _publish_token(session_id, message_id, text, sequence, epoch)
                    stored = text
        if cancel.is_set():
            raise rag.GenerationCancelled("Generation cancelled")
        with _publish_lock:
            with _lock:
                live = _turns.get(session_id)
                if live is None or live.epoch != epoch or live.cancel.is_set():
                    raise rag.GenerationCancelled("Generation cancelled")
                live.finished = True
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
    except rag.GenerationCancelled:
        return
    except GuardBlocked as blocked:
        if cancel.is_set():
            return
        with _publish_lock:
            with _lock:
                live = _turns.get(session_id)
                if live is None or live.epoch != epoch or live.cancel.is_set():
                    return
                live.finished = True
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
        if cancel.is_set():
            return
        logger.info("chat generation failed session=%s", session_id)
        with _publish_lock:
            with _lock:
                live = _turns.get(session_id)
                if live is None or live.epoch != epoch or live.cancel.is_set():
                    return
                live.finished = True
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
        reset_cancel_event(cancel_token)
        reset_stream_handle(handle_token)
        reset_chat_stream(token)
        with _lock:
            live = _turns.get(session_id)
            if live is not None and live.epoch == epoch:
                _running.discard(session_id)
                if _handles.get(session_id) is handle:
                    _handles.pop(session_id, None)
