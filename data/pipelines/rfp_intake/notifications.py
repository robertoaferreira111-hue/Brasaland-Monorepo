"""Optional hook for the first confirmation that a ticket is a valid RFP.

The pipeline does not import the API. A process that does not register a
publisher, including the reprocess and live scripts, keeps running and
emits nothing. Publisher errors are logged and do not fail intake.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

logger = logging.getLogger("brasaland.rfp_intake.notifications")

Publisher = Callable[[dict[str, Any]], None]

_lock = threading.Lock()
_publisher: Publisher | None = None
_announced: set[UUID] = set()


def register_publisher(publisher: Publisher | None) -> None:
    """Connect or clear the process-local publisher."""
    global _publisher
    with _lock:
        _publisher = publisher


def reset_for_tests() -> None:
    """Drop the publisher and the in-process announcement set."""
    global _publisher
    with _lock:
        _publisher = None
        _announced.clear()


def format_created_at(value: datetime) -> str:
    """UTC timestamp with a Z suffix, matching the briefing wire example."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    text = value.astimezone(timezone.utc).isoformat()
    if text.endswith("+00:00"):
        return text[:-6] + "Z"
    return text


def event_payload(ticket: Any, meta: Any) -> dict[str, Any]:
    """JSON object for ``rfp_ticket_created``. Null fields stay present."""
    return {
        "ticket_id": str(ticket.ticket_id),
        "rfp_id": str(ticket.rfp_id),
        "client_name": meta.client_name,
        "location": meta.location,
        "service_type": meta.service_type,
        "status": ticket.status,
        "created_at": format_created_at(ticket.created_at),
    }


def notify_first_valid_rfp(
    *,
    ticket_id: UUID,
    previously_confirmed: bool,
    payload: dict[str, Any],
) -> None:
    """Hand the payload to the publisher at most once per ticket.

    ``previously_confirmed`` is the classifier flag from before this commit.
    The in-process set also suppresses a later confirmation after a discard
    in this same process. No publisher means no announcement and no memory
    of one, so a script cannot block a later API confirmation of a ticket
    that was not yet marked valid.
    """
    with _lock:
        if previously_confirmed or ticket_id in _announced:
            return
        publisher = _publisher
        if publisher is None:
            return
        _announced.add(ticket_id)
    try:
        publisher(dict(payload))
    except Exception:
        logger.exception("RFP ticket notification failed for %s", ticket_id)
