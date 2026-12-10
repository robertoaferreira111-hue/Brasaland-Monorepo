"""Single source for Part 3 approval configuration.

Department owners come from ``DEPARTMENTS`` in
``data.pipelines.rfp_intake.constants``. They are not copied here.
Mariana Restrepo is not a department owner; she is the CEO named in
BRIEFING §2.1 / §5 / §7. Trigger ids match BRIEFING §7. This module
records who arbitrates. It does not detect conflicts or resolve them.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from data.pipelines.rfp_intake.constants import DEPARTMENTS


def _owner(department_id: str) -> str:
    return DEPARTMENTS[department_id].owner


CEO_NAME: Final[str] = "Mariana Restrepo"
CEO_TITLE: Final[str] = "CEO"

# BRIEFING §5 / §7: estimated contracts above this USD/year figure.
ANNUAL_CONTRACT_THRESHOLD_USD: Final[Decimal] = Decimal("50000")


@dataclass(frozen=True, slots=True)
class ArbitrationTrigger:
    """Fixed arbiter for one BRIEFING §7 trigger. Not an LLM."""

    trigger_id: str
    when: str
    arbiter: str
    resolution: str
    escalation_arbiter: str | None = None


ARBITRATION_TRIGGERS: Final[dict[str, ArbitrationTrigger]] = {
    "cost-vs-feasibility": ArbitrationTrigger(
        trigger_id="cost-vs-feasibility",
        when=(
            "procurement ingredient or cost estimate cannot support the "
            "per-event or per-cover price implied by operaciones"
        ),
        arbiter=_owner("marketing"),
        resolution=(
            "Raise price or reduce scope. The stored section decision is "
            "changes_requested on the mismatched section or sections."
        ),
    ),
    "setup-sla-breach": ArbitrationTrigger(
        trigger_id="setup-sla-breach",
        when="Any section promises setup or delivery under 10 business days",
        arbiter=_owner("operaciones"),
        escalation_arbiter=_owner("marketing"),
        resolution=(
            "The operaciones owner rejects the breach. The marketing owner "
            "escalates if another department still embeds it. The stored "
            "section decision is changes_requested until every section states "
            "at least 10 business days."
        ),
    ),
    "ceo-threshold": ArbitrationTrigger(
        trigger_id="ceo-threshold",
        when=(
            "Estimated annual contract value exceeds "
            f"{ANNUAL_CONTRACT_THRESHOLD_USD} USD and CEO approval is still pending"
        ),
        arbiter=CEO_NAME,
        resolution=(
            "Block final synthesis until the CEO approves. A CEO rejection "
            "stays rejected."
        ),
    ),
}

TRIGGER_IDS: Final[frozenset[str]] = frozenset(ARBITRATION_TRIGGERS)

# How many request_changes regenerations one department may run.
# This is not Part 2's RFP_RESPONSE_MAX_ITERATIONS. At the limit the
# department pauses again and the owner must approve or reject.
DEFAULT_MAX_CHANGE_ROUNDS: Final[int] = 2

# Forced arbitration rounds for one trigger on one ticket.
# These are not the department owner's change-round cap.
DEFAULT_MAX_ARBITRATION_ROUNDS: Final[int] = 2

# Actor stored on a forced decision. Never a department owner or the CEO.
ARBITRATION_ACTOR: Final[str] = "arbitration-node"

SETUP_LEAD_TIME_FLOOR: Final[Decimal] = Decimal("10")

COST_FEEDBACK: Final[str] = (
    "Raise the price or reduce the scope so the ingredient or cost estimate "
    "is below the implied price. Do not invent a figure."
)
SETUP_FEEDBACK: Final[str] = (
    "State a setup or delivery lead time of at least 10 business days."
)


def max_change_rounds() -> int:
    """Configured regeneration cap for one department approval thread."""
    raw = os.environ.get("RFP_APPROVAL_MAX_CHANGE_ROUNDS", "").strip()
    if not raw:
        return DEFAULT_MAX_CHANGE_ROUNDS
    value = int(raw)
    if value < 0:
        raise ValueError("RFP_APPROVAL_MAX_CHANGE_ROUNDS must be >= 0")
    return value


def max_arbitration_rounds() -> int:
    """Cap on forced rounds for one trigger on one ticket."""
    raw = os.environ.get("RFP_APPROVAL_MAX_ARBITRATION_ROUNDS", "").strip()
    if not raw:
        return DEFAULT_MAX_ARBITRATION_ROUNDS
    value = int(raw)
    if value < 0:
        raise ValueError("RFP_APPROVAL_MAX_ARBITRATION_ROUNDS must be >= 0")
    return value
