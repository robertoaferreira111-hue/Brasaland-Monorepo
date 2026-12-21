"""In-process fan-out for server-sent events."""

from app.events.bus import bus

__all__ = ["bus"]
