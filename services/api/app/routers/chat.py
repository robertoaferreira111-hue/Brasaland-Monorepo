"""JWT-protected chat sessions and the owner-only WebSocket channel."""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, status
from fastapi.websockets import WebSocketDisconnect
from pydantic import BaseModel, ConfigDict

from app.chat.auth import (
    CLOSE_FORBIDDEN,
    CLOSE_UNAUTHENTICATED,
    CLOSE_UNKNOWN_SESSION,
    authenticate_access_token,
    token_expired,
    token_from_auth_frame,
)
from app.chat.bus import bus
from app.chat.locations import CANONICAL_LOCATION_IDS, require_location_id
from app.chat.store import store
from app.chat.turn import generation_running, remember_user_text, request_interrupt, start_turn
from app.deps import current_user_email

logger = logging.getLogger("brasaland.chat")

router = APIRouter(tags=["chat"])


class CreateChatSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location_id: str


class ChatSessionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    agent_id: str
    user_id: str
    location_id: str
    status: str
    created_at: str


def _public_event(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if not str(key).startswith("_")}


def _error_event(session_id: str, code: str, message: str) -> dict[str, Any]:
    return {
        "event": "error",
        "data": {"session_id": session_id, "code": code, "message": message},
    }


@router.get("/chat/locations")
def list_chat_locations(
    email: Annotated[str, Depends(current_user_email)],
) -> dict[str, list[str]]:
    del email
    return {"locations": list(CANONICAL_LOCATION_IDS)}


@router.post("/chat/sessions", response_model=ChatSessionResponse)
def create_chat_session(
    body: CreateChatSessionRequest,
    email: Annotated[str, Depends(current_user_email)],
) -> ChatSessionResponse:
    try:
        location_id = require_location_id(body.location_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from None
    session = store.create(user_id=email, location_id=location_id)
    return ChatSessionResponse(**session.as_public())


async def _read_access(websocket: WebSocket, query_token: str | None) -> tuple[str, int]:
    token = query_token.strip() if isinstance(query_token, str) and query_token.strip() else None
    if token is None:
        try:
            frame = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        except (WebSocketDisconnect, RuntimeError):
            raise
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
            ) from None
        token = token_from_auth_frame(frame)
    return await anyio.to_thread.run_sync(authenticate_access_token, token)


async def _forward(
    websocket: WebSocket,
    queue: asyncio.Queue[dict[str, Any] | None],
    seen_seq: int,
) -> None:
    while True:
        item = await queue.get()
        if item is None:
            await websocket.close(code=1013)
            return
        seq = item.get("_seq")
        if isinstance(seq, int) and seq <= seen_seq:
            continue
        await websocket.send_json(_public_event(item))


def _handle_inbound(session_id: str, payload: Any) -> None:
    if not isinstance(payload, dict):
        bus.publish(session_id, _error_event(session_id, "invalid_input", "Event must be a JSON object."))
        return
    event = payload.get("event")
    data = payload.get("data")
    if event == "user_message":
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str) or not text.strip():
            bus.publish(
                session_id,
                _error_event(session_id, "invalid_input", "user_message needs text."),
            )
            return
        if isinstance(data, dict) and data.get("session_id") not in (None, session_id):
            bus.publish(
                session_id,
                _error_event(session_id, "invalid_input", "session_id does not match."),
            )
            return
        if generation_running(session_id):
            bus.publish(
                session_id,
                _error_event(
                    session_id,
                    "generation_in_progress",
                    "A reply is already being generated for this session.",
                ),
            )
            return
        _message, seq = store.append_user_message(session_id, text.strip())
        bus.publish(
            session_id,
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": text.strip()},
                "_seq": seq,
            },
        )
        remember_user_text(session_id, text.strip(), reset=True)
        start_turn(session_id, text.strip())
        return
    if event == "interrupt_requested":
        new_input = data.get("new_input") if isinstance(data, dict) else None
        if not isinstance(new_input, str) or not new_input.strip():
            bus.publish(
                session_id,
                _error_event(
                    session_id,
                    "invalid_input",
                    "interrupt_requested needs new_input.",
                ),
            )
            return
        _message, seq = store.append_user_message(session_id, new_input.strip())
        request_interrupt(
            session_id,
            new_input.strip(),
            {
                "event": "interrupt_requested",
                "data": {"session_id": session_id, "new_input": new_input.strip()},
                "_seq": seq,
            },
        )
        return
    bus.publish(
        session_id,
        _error_event(session_id, "invalid_input", "Unsupported chat event."),
    )


@router.websocket("/chat/ws/{session_id}")
async def chat_socket(
    websocket: WebSocket,
    session_id: str,
    token: Annotated[str | None, Query()] = None,
) -> None:
    await websocket.accept()
    try:
        email, exp = await _read_access(websocket, token)
    except WebSocketDisconnect:
        return
    except HTTPException:
        await websocket.close(code=CLOSE_UNAUTHENTICATED)
        return
    session = store.get(session_id)
    if session is None:
        await websocket.close(code=CLOSE_UNKNOWN_SESSION)
        return
    if session.user_id != email:
        await websocket.close(code=CLOSE_FORBIDDEN)
        return

    subscriber_id, queue = bus.subscribe(session_id)
    forward: asyncio.Task[None] | None = None
    try:
        snapshot = store.snapshot(session_id)
        if snapshot is None:
            await websocket.close(code=CLOSE_UNKNOWN_SESSION)
            return
        data, seen_seq = snapshot
        await websocket.send_json({"event": "session_snapshot", "data": data})
        forward = asyncio.create_task(_forward(websocket, queue, seen_seq))
        while True:
            if token_expired(exp):
                await websocket.close(code=CLOSE_UNAUTHENTICATED)
                return
            try:
                incoming = await websocket.receive_json()
            except WebSocketDisconnect:
                return
            except Exception:
                bus.publish(
                    session_id,
                    _error_event(session_id, "invalid_input", "Malformed chat frame."),
                )
                continue
            if token_expired(exp):
                await websocket.close(code=CLOSE_UNAUTHENTICATED)
                return
            logger.info("chat inbound event session=%s", session_id)
            _handle_inbound(session_id, incoming)
    finally:
        bus.unsubscribe(session_id, subscriber_id)
        if forward is not None:
            forward.cancel()
            with anyio.CancelScope(shield=True):
                try:
                    await forward
                except (asyncio.CancelledError, Exception):
                    pass
