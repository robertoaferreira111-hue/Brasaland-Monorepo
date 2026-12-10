"""Deterministic arbitration over stored section facts.

No model is called. A trigger is ``fired``, ``not_fired``, or
``not_evaluable``. ``not_evaluable`` is stored and is not a pass.
``ambiguous`` facts are not evaluable. Absent facts are not a breach
and are not a comparable price.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from data.pipelines.rfp_approval.config import (
    ARBITRATION_ACTOR,
    ARBITRATION_TRIGGERS,
    CEO_NAME,
    COST_FEEDBACK,
    SETUP_FEEDBACK,
    SETUP_LEAD_TIME_FLOOR,
    max_arbitration_rounds,
)
from data.pipelines.rfp_approval.decisions import estimate_ticket_annual_value
from data.pipelines.rfp_approval.facts import current_section_facts, draft_sha256, refresh_section_facts
from data.pipelines.rfp_approval.models import ApprovalDecision, ArbitrationRecord
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection

_DEPARTMENT_ORDER = ("marketing", "operaciones", "procurement", "training")
_PRICE_FIELDS = ("price_per_cover", "price_per_event")
_MONEY = Decimal("0.01")


@dataclass(frozen=True)
class TriggerEvaluation:
    trigger_id: str
    outcome: str
    reason: str
    arbiter: str
    escalated: bool
    escalated_to: str | None
    offending: tuple[str, ...]
    facts: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class CeoDecisionView:
    decision_id: str
    decision: str
    annual_value_usd: Decimal | None


@dataclass
class TicketView:
    ticket_id: UUID
    facts: dict[str, list[dict[str, Any]]]
    statuses: dict[str, str | None]
    drafts: dict[str, str]
    amount_usd: Decimal | None
    amount_source: str
    evaluable: bool
    above_threshold: bool
    ceo_decisions: list[CeoDecisionView]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _money(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(value).quantize(_MONEY)


def _text(value: Decimal | None) -> str | None:
    quantized = _money(value)
    if quantized is None:
        return None
    return format(quantized, "f")


def _ordered(departments: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    wanted = set(departments)
    return tuple(department for department in _DEPARTMENT_ORDER if department in wanted)


def load_ticket_view(ticket_id: UUID) -> TicketView:
    """Refresh current drafts and return the facts arbitration reads."""
    with session() as db:
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        department_ids = [row.department_id for row in sections]
    for department_id in department_ids:
        refresh_section_facts(ticket_id, department_id)
    facts = {
        department_id: current_section_facts(ticket_id, department_id)
        for department_id in department_ids
    }
    with session() as db:
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        decision_rows = list(
            db.exec(
                select(ApprovalDecision).where(ApprovalDecision.ticket_id == ticket_id)
            ).all()
        )
        ceo_rows = [
            row
            for row in decision_rows
            if row.department_id is None and row.actor == CEO_NAME
        ]
        statuses = {row.department_id: row.approval_status for row in sections}
        drafts = {row.department_id: row.draft_content or "" for row in sections}
        ceo_decisions = [
            CeoDecisionView(
                decision_id=str(row.decision_id),
                decision=row.decision,
                annual_value_usd=_money(row.annual_value_usd),
            )
            for row in sorted(ceo_rows, key=lambda item: (item.created_at, str(item.decision_id)))
        ]
    estimate = estimate_ticket_annual_value(ticket_id)
    amount = _money(estimate.amount_usd)
    return TicketView(
        ticket_id=ticket_id,
        facts=facts,
        statuses=statuses,
        drafts=drafts,
        amount_usd=amount,
        amount_source=estimate.source,
        evaluable=estimate.evaluable,
        above_threshold=estimate.threshold == "above_threshold",
        ceo_decisions=ceo_decisions,
    )


def state_digest(view: TicketView) -> str:
    """Identity of the facts, section statuses, annual value, and CEO rows."""
    fact_rows = []
    for department_id in _ordered(tuple(view.facts)):
        for fact in view.facts[department_id]:
            fact_rows.append(
                {
                    "fact_id": fact.get("fact_id"),
                    "department_id": department_id,
                    "draft_sha256": fact.get("draft_sha256"),
                    "fact_key": fact.get("fact_key"),
                    "status": fact.get("status"),
                    "amount": _text(fact.get("amount")),
                    "quantity": _text(fact.get("quantity")),
                    "currency": fact.get("currency"),
                    "unit_basis": fact.get("unit_basis"),
                }
            )
    fact_rows.sort(key=lambda item: (item["department_id"], item["fact_key"] or "", item["fact_id"] or ""))
    payload = {
        "drafts": {department: draft_sha256(view.drafts.get(department)) for department in _ordered(tuple(view.drafts))},
        "statuses": {department: view.statuses.get(department) for department in _ordered(tuple(view.statuses))},
        "facts": fact_rows,
        "annual_value_usd": _text(view.amount_usd),
        "annual_source": view.amount_source,
        "above_threshold": view.above_threshold,
        "evaluable": view.evaluable,
        "ceo": [
            {
                "decision_id": row.decision_id,
                "decision": row.decision,
                "annual_value_usd": _text(row.annual_value_usd),
            }
            for row in view.ceo_decisions
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _fact_evidence(fact: dict[str, Any], department_id: str) -> dict[str, Any]:
    return {
        "fact_id": fact.get("fact_id"),
        "department_id": department_id,
        "field": fact.get("field"),
        "status": fact.get("status"),
        "span_text": fact.get("span_text"),
        "span_start": fact.get("span_start"),
        "span_end": fact.get("span_end"),
        "draft_sha256": fact.get("draft_sha256"),
        "amount": _text(fact.get("amount")),
        "quantity": _text(fact.get("quantity")),
        "currency": fact.get("currency"),
        "unit_basis": fact.get("unit_basis"),
    }


def _relevant(facts: dict[str, list[dict[str, Any]]], department_id: str, fields: tuple[str, ...]) -> list[dict[str, Any]]:
    return [
        fact
        for fact in facts.get(department_id, [])
        if fact.get("field") in fields
    ]


def evaluate_cost(facts: dict[str, list[dict[str, Any]]]) -> TriggerEvaluation:
    """Compare a present procurement cost with a present operaciones price.

    Evaluable only when both are present, share a unit basis, and share a
    currency. No conversion and no margin are applied.
    """
    spec = ARBITRATION_TRIGGERS["cost-vs-feasibility"]
    prices = [
        fact
        for fact in _relevant(facts, "operaciones", _PRICE_FIELDS)
        if fact.get("status") == "present"
        and fact.get("amount") is not None
        and fact.get("currency") in {"USD", "COP"}
        and fact.get("unit_basis") in {"per_cover", "per_event"}
    ]
    costs = [
        fact
        for fact in _relevant(facts, "procurement", ("ingredient_cost",))
        if fact.get("status") == "present"
        and fact.get("amount") is not None
        and fact.get("currency") in {"USD", "COP"}
        and fact.get("unit_basis") in {"per_cover", "per_event"}
    ]
    considered = tuple(
        _fact_evidence(fact, "operaciones")
        for fact in _relevant(facts, "operaciones", _PRICE_FIELDS)
    ) + tuple(
        _fact_evidence(fact, "procurement")
        for fact in _relevant(facts, "procurement", ("ingredient_cost",))
    )
    ambiguous = any(
        fact.get("status") == "ambiguous"
        for fact in _relevant(facts, "operaciones", _PRICE_FIELDS)
        + _relevant(facts, "procurement", ("ingredient_cost",))
    )
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for cost in costs:
        for price in prices:
            if cost.get("unit_basis") == price.get("unit_basis") and cost.get("currency") == price.get("currency"):
                pairs.append((cost, price))
    if not pairs:
        if prices and costs:
            reason = "unit basis or currency does not match"
        elif ambiguous:
            reason = "ambiguous figure"
        else:
            reason = "procurement cost or operaciones price is not present"
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="not_evaluable",
            reason=reason,
            arbiter=spec.arbiter,
            escalated=False,
            escalated_to=None,
            offending=(),
            facts=considered,
        )
    fired = any(Decimal(cost["amount"]) >= Decimal(price["amount"]) for cost, price in pairs)
    return TriggerEvaluation(
        trigger_id=spec.trigger_id,
        outcome="fired" if fired else "not_fired",
        reason=(
            "cost estimate is greater than or equal to the implied price"
            if fired
            else "cost estimate is below the implied price"
        ),
        arbiter=spec.arbiter,
        escalated=False,
        escalated_to=None,
        offending=("operaciones", "procurement") if fired else (),
        facts=considered,
    )


def evaluate_setup(facts: dict[str, list[dict[str, Any]]]) -> TriggerEvaluation:
    """Fire when a present setup lead time is below 10 business days.

    A missing lead time promised nothing. An ambiguous lead time is not evaluable
    unless a present value is already below the floor.
    """
    spec = ARBITRATION_TRIGGERS["setup-sla-breach"]
    breaches: list[str] = []
    ambiguous: list[str] = []
    considered: list[dict[str, Any]] = []
    for department_id in _DEPARTMENT_ORDER:
        for fact in facts.get(department_id, []):
            if fact.get("field") != "setup_lead_time":
                continue
            considered.append(_fact_evidence(fact, department_id))
            if fact.get("status") == "present" and fact.get("quantity") is not None:
                if Decimal(fact["quantity"]) < SETUP_LEAD_TIME_FLOOR:
                    breaches.append(department_id)
            elif fact.get("status") == "ambiguous":
                ambiguous.append(department_id)
    offending = _ordered(breaches)
    if offending:
        others = any(department_id != "operaciones" for department_id in offending)
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="fired",
            reason="setup lead time is below 10 business days",
            arbiter=spec.arbiter,
            escalated=others,
            escalated_to=spec.escalation_arbiter if others else None,
            offending=offending,
            facts=tuple(considered),
        )
    if ambiguous:
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="not_evaluable",
            reason="ambiguous lead time",
            arbiter=spec.arbiter,
            escalated=False,
            escalated_to=None,
            offending=(),
            facts=tuple(considered),
        )
    return TriggerEvaluation(
        trigger_id=spec.trigger_id,
        outcome="not_fired",
        reason="no section states a setup lead time below 10 business days",
        arbiter=spec.arbiter,
        escalated=False,
        escalated_to=None,
        offending=(),
        facts=tuple(considered),
    )


def evaluate_ceo(
    *,
    amount_usd: Decimal | None,
    evaluable: bool,
    above_threshold: bool,
    ceo_decisions: list[CeoDecisionView],
) -> TriggerEvaluation:
    """Apply the CEO threshold. Unknown value is not a pass and does not approve."""
    spec = ARBITRATION_TRIGGERS["ceo-threshold"]
    if any(row.decision == "rejected" for row in ceo_decisions):
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="fired",
            reason="ceo rejected",
            arbiter=spec.arbiter,
            escalated=False,
            escalated_to=None,
            offending=(),
            facts=(),
        )
    if not evaluable or amount_usd is None:
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="not_evaluable",
            reason="annual_value_unknown",
            arbiter=spec.arbiter,
            escalated=False,
            escalated_to=None,
            offending=(),
            facts=(),
        )
    if not above_threshold:
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="not_fired",
            reason="estimated annual value is not above 50000 USD",
            arbiter=spec.arbiter,
            escalated=False,
            escalated_to=None,
            offending=(),
            facts=(),
        )
    matched = any(
        row.decision == "approved" and row.annual_value_usd == _money(amount_usd)
        for row in ceo_decisions
    )
    if matched:
        return TriggerEvaluation(
            trigger_id=spec.trigger_id,
            outcome="not_fired",
            reason="ceo approved for this annual value",
            arbiter=spec.arbiter,
            escalated=False,
            escalated_to=None,
            offending=(),
            facts=(),
        )
    return TriggerEvaluation(
        trigger_id=spec.trigger_id,
        outcome="fired",
        reason="estimated annual value is above 50000 USD and CEO approval is pending",
        arbiter=spec.arbiter,
        escalated=False,
        escalated_to=None,
        offending=(),
        facts=(),
    )


def evaluate_ticket(view: TicketView) -> list[TriggerEvaluation]:
    return [
        evaluate_cost(view.facts),
        evaluate_setup(view.facts),
        evaluate_ceo(
            amount_usd=view.amount_usd,
            evaluable=view.evaluable,
            above_threshold=view.above_threshold,
            ceo_decisions=view.ceo_decisions,
        ),
    ]


def _resolution(
    evaluation: TriggerEvaluation,
    statuses: dict[str, str | None],
    force_count: int,
    cap: int,
) -> str:
    if evaluation.outcome != "fired":
        return "none"
    if evaluation.trigger_id == "ceo-threshold":
        if evaluation.reason == "ceo rejected":
            return "ceo_rejected"
        return "awaiting_ceo"
    if any(statuses.get(department_id) == "rejected" for department_id in evaluation.offending):
        return "blocked_rejection"
    if force_count >= cap:
        return "unresolved_escalated"
    return "request_changes"


def _feedback(evaluation: TriggerEvaluation) -> str:
    text = COST_FEEDBACK if evaluation.trigger_id == "cost-vs-feasibility" else SETUP_FEEDBACK
    return f"trigger={evaluation.trigger_id}; arbiter={evaluation.arbiter}; {text}"


def _public_record(row: ArbitrationRecord) -> dict[str, Any]:
    return {
        "record_id": str(row.record_id),
        "ticket_id": str(row.ticket_id),
        "trigger_id": row.trigger_id,
        "outcome": row.outcome,
        "evidence": row.evidence,
        "arbiter": row.arbiter,
        "actor": row.actor,
        "resolution": row.resolution,
        "round": row.round,
        "escalated": row.escalated,
        "escalated_to": row.escalated_to,
        "idempotency_key": row.idempotency_key,
        "created_at": row.created_at.isoformat(),
    }


def persist_evaluation(
    view: TicketView,
    evaluation: TriggerEvaluation,
    *,
    digest: str,
) -> tuple[dict[str, Any], bool]:
    """Insert one arbitration row, or return the row for this fact version."""
    key = f"{view.ticket_id}:{evaluation.trigger_id}:{digest}"
    cap = max_arbitration_rounds()
    with session() as db:
        existing = db.exec(
            select(ArbitrationRecord).where(ArbitrationRecord.idempotency_key == key)
        ).one_or_none()
        if existing is not None:
            return _public_record(existing), False
        prior = list(
            db.exec(
                select(ArbitrationRecord).where(
                    ArbitrationRecord.ticket_id == view.ticket_id,
                    ArbitrationRecord.trigger_id == evaluation.trigger_id,
                )
            ).all()
        )
        force_count = sum(1 for row in prior if row.resolution == "request_changes")
        resolution = _resolution(evaluation, view.statuses, force_count, cap)
        evidence = {
            "reason": evaluation.reason,
            "facts": list(evaluation.facts),
            "drafts": {
                department_id: draft_sha256(view.drafts.get(department_id))
                for department_id in evaluation.offending
            },
            "annual_value_usd": _text(view.amount_usd),
            "section_statuses": {
                department_id: view.statuses.get(department_id)
                for department_id in _ordered(tuple(view.statuses))
            },
        }
        row = ArbitrationRecord.create(
            ticket_id=view.ticket_id,
            trigger_id=evaluation.trigger_id,
            outcome=evaluation.outcome,
            evidence=evidence,
            arbiter=evaluation.arbiter,
            actor=ARBITRATION_ACTOR,
            resolution=resolution,
            round=force_count + (1 if resolution == "request_changes" else 0),
            escalated=evaluation.escalated,
            escalated_to=evaluation.escalated_to,
            idempotency_key=key,
            created_at=_utcnow(),
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.exec(
                select(ArbitrationRecord).where(ArbitrationRecord.idempotency_key == key)
            ).one()
            return _public_record(existing), False
        db.refresh(row)
        return _public_record(row), True


def latest_records(ticket_id: UUID) -> list[dict[str, Any]]:
    with session() as db:
        rows = list(
            db.exec(
                select(ArbitrationRecord).where(ArbitrationRecord.ticket_id == ticket_id)
            ).all()
        )
        latest: dict[str, ArbitrationRecord] = {}
        for row in rows:
            current = latest.get(row.trigger_id)
            if current is None or (row.created_at, str(row.record_id)) >= (
                current.created_at,
                str(current.record_id),
            ):
                latest[row.trigger_id] = row
        return [
            _public_record(latest[trigger_id])
            for trigger_id in ("cost-vs-feasibility", "setup-sla-breach", "ceo-threshold")
            if trigger_id in latest
        ]


def _already_forced(ticket_id: UUID, department_id: str, trigger_id: str, draft_hash: str) -> bool:
    with session() as db:
        rows = list(
            db.exec(
                select(ApprovalDecision).where(
                    ApprovalDecision.ticket_id == ticket_id,
                    ApprovalDecision.department_id == department_id,
                    ApprovalDecision.actor == ARBITRATION_ACTOR,
                )
            ).all()
        )
        return any(
            trigger_id in (row.idempotency_key or "") and draft_hash in (row.idempotency_key or "")
            for row in rows
        )


def apply_evaluations(
    view: TicketView,
    *,
    digest: str,
    database_url: str,
    chat: Any | None,
) -> bool:
    """Persist every trigger and force changes for a new firing version.

    Returns whether a department thread was resumed or re-entered.
    """
    from data.pipelines.rfp_approval.graph import force_department_changes

    applied = False
    for evaluation in evaluate_ticket(view):
        record, _created = persist_evaluation(view, evaluation, digest=digest)
        if record["resolution"] != "request_changes":
            continue
        comment = _feedback(evaluation)
        for department_id in evaluation.offending:
            if view.statuses.get(department_id) == "rejected":
                continue
            current_hash = draft_sha256(view.drafts.get(department_id))
            evidence_hash = (record["evidence"].get("drafts") or {}).get(department_id)
            if evidence_hash and current_hash != evidence_hash:
                continue
            if _already_forced(view.ticket_id, department_id, evaluation.trigger_id, current_hash):
                continue
            force_department_changes(
                view.ticket_id,
                department_id,
                comment=comment,
                trigger_id=evaluation.trigger_id,
                arbiter=evaluation.arbiter,
                database_url=database_url,
                chat=chat,
            )
            applied = True
    return applied


def readiness_reasons(ticket_id: UUID) -> tuple[bool, list[str]]:
    """Checklist for final synthesis. Synthesis itself is not run."""
    from data.pipelines.rfp_approval.graph import _active_departments
    from data.pipelines.rfp_intake.models import RfpMetadata, Ticket

    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        active = _active_departments(ticket, meta, sections)
        statuses = {row.department_id: row.approval_status for row in sections}
    reasons: list[str] = []
    for department_id in active:
        if statuses.get(department_id) != "approved":
            reasons.append(f"department_not_approved:{department_id}")
    for department_id in _ordered(tuple(statuses)):
        if statuses.get(department_id) == "rejected":
            reasons.append(f"section_rejected:{department_id}")
    for record in latest_records(ticket_id):
        if record["trigger_id"] == "ceo-threshold":
            continue
        resolution = record["resolution"]
        if resolution == "request_changes":
            reasons.append(f"conflict_open:{record['trigger_id']}")
        elif resolution == "unresolved_escalated":
            reasons.append(f"conflict_unresolved_escalated:{record['trigger_id']}")
        elif resolution == "blocked_rejection":
            reasons.append(f"conflict_blocked_rejection:{record['trigger_id']}")
    estimate = estimate_ticket_annual_value(ticket_id)
    ceo_rejected = False
    ceo_matched = False
    with session() as db:
        decision_rows = list(
            db.exec(
                select(ApprovalDecision).where(ApprovalDecision.ticket_id == ticket_id)
            ).all()
        )
        ceo_rows = [
            (row.decision, _money(row.annual_value_usd))
            for row in decision_rows
            if row.department_id is None and row.actor == CEO_NAME
        ]
    amount = _money(estimate.amount_usd)
    for decision, decided_amount in ceo_rows:
        if decision == "rejected":
            ceo_rejected = True
        if decision == "approved" and amount is not None and decided_amount == amount:
            ceo_matched = True
    if not estimate.evaluable:
        reasons.append("annual_value_unknown")
    elif ceo_rejected:
        reasons.append("ceo_rejected")
    elif estimate.threshold == "above_threshold" and not ceo_matched:
        reasons.append("ceo_pending")
    return (not reasons, reasons)
