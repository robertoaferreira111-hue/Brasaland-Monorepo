"""LangGraph thread ids for Part 3 approval.

One ticket has one coordinator thread and one thread per department.
Ids are ``rfp-{ticket_id}:{suffix}`` where ``ticket_id`` is the canonical
UUID and ``suffix`` is either a BRIEFING department id or ``coordinator``.

Those suffixes are disjoint, and the ticket id is a UUID, so two tickets
or two departments cannot produce the same id.
"""

from __future__ import annotations

from uuid import UUID

from data.pipelines.rfp_intake.constants import assert_department_id

COORDINATOR_SUFFIX = "coordinator"


def _ticket(ticket_id: UUID | str) -> str:
    try:
        parsed = ticket_id if isinstance(ticket_id, UUID) else UUID(str(ticket_id))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"ticket_id must be a UUID, got {ticket_id!r}") from exc
    return str(parsed)


def department_thread_id(ticket_id: UUID | str, department_id: str) -> str:
    """Thread id for one department branch of one ticket."""
    department = assert_department_id(department_id)
    return f"rfp-{_ticket(ticket_id)}:{department}"


def coordinator_thread_id(ticket_id: UUID | str) -> str:
    """Thread id for ticket-level coordination, including CEO approval."""
    return f"rfp-{_ticket(ticket_id)}:{COORDINATOR_SUFFIX}"
