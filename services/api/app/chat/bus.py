"""In-memory pub/sub keyed by chat.<session_id>.

Producers publish events and never see sockets. A full subscriber queue
disconnects that subscriber only. Other subscribers and the producer continue.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

logger = logging.getLogger("brasaland.chat")

QUEUE_MAXSIZE = 512


def channel_name(session_id: str) -> str:
    return f"chat.{session_id}"


class ChatBus:
    def __init__(self, maxsize: int = QUEUE_MAXSIZE) -> None:
        self.maxsize = maxsize
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: dict[str, dict[int, asyncio.Queue[dict[str, Any] | None]]] = {}
        self._next = 0

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop

    def subscribe(self, session_id: str) -> tuple[int, asyncio.Queue[dict[str, Any] | None]]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=self.maxsize)
        with self._lock:
            self._next += 1
            sid = self._next
            self._subs.setdefault(session_id, {})[sid] = queue
        return sid, queue

    def unsubscribe(self, session_id: str, sid: int) -> None:
        with self._lock:
            channel = self._subs.get(session_id)
            if channel is None:
                return
            channel.pop(sid, None)
            if not channel:
                self._subs.pop(session_id, None)

    def subscriber_count(self, session_id: str) -> int:
        with self._lock:
            return len(self._subs.get(session_id, {}))

    def publish(self, session_id: str, payload: dict[str, Any]) -> None:
        """Fan out one event. Never waits for a subscriber."""
        try:
            with self._lock:
                loop = self._loop
                queues = list(self._subs.get(session_id, {}).items())
            if loop is None or loop.is_closed() or not queues:
                return
            body = dict(payload)
            for sid, queue in queues:
                loop.call_soon_threadsafe(self._offer, session_id, sid, queue, body)
        except Exception:
            logger.exception("chat publish failed")

    def reset_for_tests(self) -> None:
        with self._lock:
            self._subs.clear()
            self._loop = None
            self._next = 0

    def _offer(
        self,
        session_id: str,
        sid: int,
        queue: asyncio.Queue[dict[str, Any] | None],
        item: dict[str, Any],
    ) -> None:
        if queue.full():
            logger.info("dropping slow chat subscriber session=%s", session_id)
            self.unsubscribe(session_id, sid)
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                return
            return
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            self.unsubscribe(session_id, sid)


bus = ChatBus()
