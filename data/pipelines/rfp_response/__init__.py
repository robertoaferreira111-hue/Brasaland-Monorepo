"""Part 2 proposal response.

``draft_ticket`` stores one first draft per active department.
``run_response`` claims the ticket, drafts, evaluates in parallel, and runs
the bounded generator-evaluator loop. Routers only trigger and read.
"""

from data.pipelines.rfp_response.loop import run_response
from data.pipelines.rfp_response.orchestrator import draft_ticket
from data.pipelines.rfp_response.synthesizer import assignment_tickets, average_iterations

__all__ = [
    "assignment_tickets",
    "average_iterations",
    "draft_ticket",
    "run_response",
]
