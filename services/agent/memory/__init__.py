"""Explicit operational-memory interface for the manager-support agent.

query_node loads active facts and the session pending proposal as untrusted
answer context. Conversational writes still require DecisionStore approval.
MemoryStore.create remains a server-side authorized write, not a graph path.
"""

from services.agent.memory.locations import CANONICAL_LOCATIONS, resolve_location
from services.agent.memory.models import (
    DuplicateActiveMemory,
    InvalidMemory,
    MemoryNotFound,
    MemoryRecord,
    MemoryUnavailable,
    ProhibitedMemory,
    WriteResult,
)
from services.agent.memory.store import MemoryStore

__all__ = [
    "CANONICAL_LOCATIONS",
    "DuplicateActiveMemory",
    "InvalidMemory",
    "MemoryNotFound",
    "MemoryRecord",
    "MemoryStore",
    "MemoryUnavailable",
    "ProhibitedMemory",
    "WriteResult",
    "resolve_location",
]
