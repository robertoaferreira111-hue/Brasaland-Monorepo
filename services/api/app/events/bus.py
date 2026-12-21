"""Thread-safe in-process fan-out from the intake thread to async subscribers.

``publish`` schedules a queue offer and returns. A full subscriber queue
drops its oldest item. Disconnect removes the queue.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

logger = logging.getLogger("brasaland.events")

QUEUE_MAXSIZE = 16


class EventBus:
    def __init__(self, maxsize: int = QUEUE_MAXSIZE) -> None:
        self.maxsize = maxsize
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: dict[int, asyncio.Queue[dict[str, Any] | None]] = {}
        self._next = 0
        self._closed = False

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop
            self._closed = False

    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def subscribe(self) -> tuple[int, asyncio.Queue[dict[str, Any] | None]]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=self.maxsize)
        with self._lock:
            self._next += 1
            sid = self._next
            self._subs[sid] = queue
        return sid, queue

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._subs.pop(sid, None)

    def publish(self, payload: dict[str, Any]) -> None:
        """Schedule delivery. Never raises and never waits for a subscriber."""
        try:
            with self._lock:
                if self._closed:
                    return
                loop = self._loop
                queues = list(self._subs.values())
            if loop is None or loop.is_closed() or not queues:
                return
            body = dict(payload)
            for queue in queues:
                loop.call_soon_threadsafe(self._offer, queue, body)
        except Exception:
            logger.exception("dropped rfp ticket notification")

    def close(self) -> None:
        """Wake subscribers so an open stream can end on shutdown."""
        with self._lock:
            self._closed = True
            loop = self._loop
            queues = list(self._subs.values())
            self._subs.clear()
        if loop is None or loop.is_closed():
            return
        for queue in queues:
            try:
                loop.call_soon_threadsafe(self._offer, queue, None)
            except RuntimeError:
                return

    def reset_for_tests(self) -> None:
        with self._lock:
            self._subs.clear()
            self._loop = None
            self._closed = False
            self._next = 0

    @staticmethod
    def _offer(
        queue: asyncio.Queue[dict[str, Any] | None],
        item: dict[str, Any] | None,
    ) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                return
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            return


bus = EventBus()
