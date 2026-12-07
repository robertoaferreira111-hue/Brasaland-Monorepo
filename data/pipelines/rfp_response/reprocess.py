"""Stop Part 1 reprocess once Part 2 output exists.

Choice: refuse, do not try to merge drafts back into rows the orchestrator
deletes. ``orchestrator_node`` removes every ``department_sections`` row for
the ticket and inserts new ones. Preserving drafts inside that delete would
change Part 1's replacement behavior for tickets that are still in Part 1.

Reprocess still runs for ``analyzing``, ``discarded``, and ``intake_complete``
when no section has ``draft_content`` or ``evaluation_results``. Those tickets
have not left the Part 1 handoff. After the Part 2 claim moves a ticket to
``drafting`` (or any later status), or after a section holds Part 2 output,
reprocess raises ``ReprocessRefused`` and the runner does not record
``pipeline_error`` and does not start the graph.
"""

from __future__ import annotations

from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_intake.constants import PART1_STATUSES
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, Ticket


class ReprocessRefused(RuntimeError):
    """Part 1 reprocess must not destroy Part 2 drafts or evaluations."""

    def __init__(self, ticket_id: UUID, reason: str) -> None:
        self.ticket_id = ticket_id
        self.reason = reason
        super().__init__(f"reprocess refused for {ticket_id}: {reason}")


def assert_reprocess_allowed(
    ticket: Ticket,
    sections: list[DepartmentSection],
) -> None:
    """Raise when this ticket's Part 2 output would be deleted."""
    if ticket.status not in PART1_STATUSES:
        raise ReprocessRefused(
            ticket.ticket_id,
            (
                f"status is {ticket.status}; the ticket has left intake_complete "
                "and Part 2 output is kept"
            ),
        )
    for section in sections:
        if section.draft_content is not None or section.evaluation_results is not None:
            raise ReprocessRefused(
                ticket.ticket_id,
                (
                    f"department {section.department_id} already has Part 2 output "
                    "(draft_content or evaluation_results)"
                ),
            )


def refuse_reprocess(ticket_id: UUID) -> None:
    """Load the ticket and refuse reprocess when Part 2 output must be kept.

    A missing ticket is left for the intake graph to report. There is no
    Part 2 row to protect.
    """
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).first()
        if ticket is None:
            return
        sections = list(
            db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id
                )
            ).all()
        )
    assert_reprocess_allowed(ticket, sections)
