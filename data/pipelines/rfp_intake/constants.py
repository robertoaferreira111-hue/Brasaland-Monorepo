"""Single source for Brasaland RFP departments and ticket statuses.

Department ids and owners match Brasaland BRIEFING §2.1.
Ticket statuses match BRIEFING §2.3. Part 1 code may only set PART1_STATUSES.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class Department:
    department_id: str
    name: str
    owner: str
    role: str


DEPARTMENTS: Final[dict[str, Department]] = {
    "marketing": Department(
        department_id="marketing",
        name="Marketing and Digital Experience",
        owner="Camila Ospina",
        role="Brand terms, exclusivity, co-branding, offer validity. Owns the ticket.",
    ),
    "operaciones": Department(
        department_id="operaciones",
        name="Restaurant Operations",
        owner="Felipe Guerrero",
        role="Operational feasibility: kitchen/staff capacity, setup times, cost per event.",
    ),
    "procurement": Department(
        department_id="procurement",
        name="Procurement and Suppliers",
        owner="Lucía Fernández",
        role="Estimated ingredient cost based on volume, supplier lead times.",
    ),
    "training": Department(
        department_id="training",
        name="Training and Quality Standards",
        owner="Jake Morrison",
        role="New recipe or standard development and certification time when required.",
    ),
}

DEPARTMENT_IDS: Final[frozenset[str]] = frozenset(DEPARTMENTS)

# Classifier borderline: is_rfp=true still proceeds below this, but the
# synthesizer flags low_classifier_confidence for Marketing.
CLASSIFIER_BORDERLINE_CONFIDENCE: Final[float] = 0.70

# Worker LLM retries (align with pipeline-style three-attempt convention).
WORKER_MAX_ATTEMPTS: Final[int] = 3
WORKER_RETRY_DELAY_SECONDS: Final[float] = 0.5

# Analyzing tickets with no pipeline_error older than this are marked stalled
# on GET (derived flag; not a status). Override with RFP_STALL_THRESHOLD_SECONDS.
DEFAULT_STALL_THRESHOLD_SECONDS: Final[int] = 900

# Part 1 only — analyzers and writers must use these.
PART1_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "analyzing",
        "intake_complete",
        "discarded",
    }
)

# Part 2 writers may set only these. Part 3 statuses stay unsettable.
PART2_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "drafting",
        "under_evaluation",
        "needs_human_review",
    }
)

PART3_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "waiting_for_approval",
        "done",
    }
)

# Full ticket lifecycle (Parts 1–3). Later values are declared but never set in Part 1.
TICKET_STATUSES: Final[tuple[str, ...]] = (
    "analyzing",
    "discarded",
    "intake_complete",
    "drafting",
    "under_evaluation",
    "needs_human_review",
    "waiting_for_approval",
    "done",
)

APPROVAL_STATUSES: Final[frozenset[str]] = frozenset(
    {
        "pending",
        "approved",
        "rejected",
        "changes_requested",
    }
)


class DomainConstraintError(ValueError):
    """Raised when a department id or ticket status is outside the BRIEFING set."""


def assert_department_id(department_id: str) -> str:
    if department_id not in DEPARTMENT_IDS:
        raise DomainConstraintError(
            f"invalid department_id {department_id!r}; "
            f"expected one of {sorted(DEPARTMENT_IDS)}"
        )
    return department_id


def assert_ticket_status(status: str) -> str:
    if status not in TICKET_STATUSES:
        raise DomainConstraintError(
            f"invalid ticket status {status!r}; "
            f"expected one of {list(TICKET_STATUSES)}"
        )
    return status


def assert_part1_status(status: str) -> str:
    """Validate a status that Part 1 code is allowed to set."""
    if status not in PART1_STATUSES:
        raise DomainConstraintError(
            f"Part 1 cannot set status {status!r}; "
            f"allowed: {sorted(PART1_STATUSES)}"
        )
    return status


def assert_part2_status(status: str) -> str:
    """Validate a status that Part 2 code is allowed to set.

    ``waiting_for_approval`` and ``done`` are Part 3 and are rejected here.
    """
    if status not in PART2_STATUSES:
        raise DomainConstraintError(
            f"Part 2 cannot set status {status!r}; "
            f"allowed: {sorted(PART2_STATUSES)}"
        )
    return status


def assert_part3_status(status: str) -> str:
    """Validate a status that Part 3 code is allowed to set.

    Does not check the ticket's current status. ``Ticket.set_part3_status``
    enforces the legal edges.
    """
    if status not in PART3_STATUSES:
        raise DomainConstraintError(
            f"Part 3 cannot set status {status!r}; "
            f"allowed: {sorted(PART3_STATUSES)}"
        )
    return status


def assert_approval_status(status: str | None) -> str | None:
    if status is None:
        return None
    if status not in APPROVAL_STATUSES:
        raise DomainConstraintError(
            f"invalid approval_status {status!r}; "
            f"expected one of {sorted(APPROVAL_STATUSES)}"
        )
    return status


def suggested_contact_for(department_id: str) -> str:
    """BRIEFING owner line used as the default suggested contact role."""
    dept = DEPARTMENTS[assert_department_id(department_id)]
    return f"{dept.name} — {dept.owner}"
