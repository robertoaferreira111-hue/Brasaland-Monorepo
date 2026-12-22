"""Authenticated server-sent events for RFP ticket notifications."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Header, HTTPException, status
from fastapi.responses import StreamingResponse

from app.database import lookup_user_by_email
from app.events.bus import bus
from app.security import decode_token

router = APIRouter(tags=["events"])

KEEPALIVE_SECONDS = 15.0


def authenticate_access_header(authorization: str | None) -> tuple[str, int]:
    """Same access-token rules as the RFP routes, without holding the user DB.

    The TinyDB lookup opens and closes before this returns, so an idle stream
    does not keep the staff lock or a database connection.
    """
    if authorization is None or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    payload = decode_token(token, expected_type="access")
    email = payload["sub"]
    if lookup_user_by_email(email) is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    exp = payload.get("exp")
    if not isinstance(exp, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )
    return email, exp


def format_sse(payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: rfp_ticket_created\ndata: {data}\n\n"


async def _frames(exp: int) -> AsyncIterator[str]:
    sid, queue = bus.subscribe()
    try:
        yield ": connected\n\n"
        while True:
            # Disconnect is observed by _EventStream, which cancels this
            # generator. Do not await request.is_disconnected() here: that
            # receive waits until a message arrives and would stall the body.
            if bus.is_closed():
                break
            if time.time() >= exp:
                break
            timeout = min(KEEPALIVE_SECONDS, max(0.0, exp - time.time()))
            try:
                item = await asyncio.wait_for(queue.get(), timeout)
            except TimeoutError:
                if bus.is_closed() or time.time() >= exp:
                    break
                yield ": keepalive\n\n"
                continue
            if item is None:
                break
            yield format_sse(item)
    finally:
        bus.unsubscribe(sid)


class _EventStream(StreamingResponse):
    """Stop the body when the client disconnects.

    Uvicorn does not cancel a streaming response until the next send, so an
    idle subscriber would keep its queue until the following keepalive.
    Listening on the receive channel releases that queue as soon as the
    socket closes.
    """

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def stop_after(func: Callable[[], Awaitable[None]]) -> None:
            await func()
            task_group.cancel_scope.cancel()

        async with anyio.create_task_group() as task_group:
            task_group.start_soon(stop_after, partial(self.stream_response, send))
            task_group.start_soon(
                stop_after, partial(self.listen_for_disconnect, receive)
            )


@router.get("/events/stream")
async def event_stream(
    authorization: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    # lookup_user_by_email waits on the TinyDB lock. Keep that wait off the
    # event loop so a held lock cannot stop /health and other requests.
    _email, exp = await anyio.to_thread.run_sync(
        authenticate_access_header, authorization
    )
    return _EventStream(
        _frames(exp),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
