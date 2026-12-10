"""Ticket-level coordinator.

Nodes:

    START -> assess -> arbitrate -> ceo_gate -> readiness -> END

``ceo_gate`` is the only interrupt. Department threads are not paused by
this graph. The thread id is ``rfp-{ticket_id}:coordinator``.

``run_coordinator`` is safe to call again. The same fact versions do not
insert another arbitration row. ``submit_ceo_decision`` checks the actor
and the annual value before it resumes the interrupt.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

from data.pipelines.rfp_approval.arbitration import (
    apply_evaluations,
    evaluate_ceo,
    latest_records,
    load_ticket_view,
    readiness_reasons,
    state_digest,
)
from data.pipelines.rfp_approval.checkpointer import SchemaPinnedSaver, open_checkpointer
from data.pipelines.rfp_approval.config import ARBITRATION_ACTOR, CEO_NAME, max_arbitration_rounds
from data.pipelines.rfp_approval.decisions import (
    ensure_ticket_mutable,
    record_ceo_decision,
    ticket_status,
)
from data.pipelines.rfp_approval.graph import ApprovalGateError
from data.pipelines.rfp_approval.threads import COORDINATOR_SUFFIX, coordinator_thread_id
from data.pipelines.rfp_approval.trace import AGENT_ID, append_trace
from data.pipelines.rfp_response.generators.plumbing import ChatFn

_STORED = {"approve": "approved", "reject": "rejected"}


def _append_traces(
    current: list[dict[str, Any]] | None,
    update: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    merged = list(current or [])
    seen = {item.get("idempotency_key") for item in merged}
    for item in update or []:
        key = item.get("idempotency_key")
        if key in seen:
            continue
        merged.append(item)
        seen.add(key)
    return merged


class CoordinatorState(TypedDict, total=False):
    ticket_id: str
    digest: str
    applied_force: bool
    traces: Annotated[list[dict[str, Any]], _append_traces]


@dataclass(frozen=True)
class CoordinatorResult:
    ticket_id: str
    thread_id: str
    ready: bool
    reasons: list[str]
    triggers: list[dict[str, Any]]
    interrupted: bool
    applied_force: bool
    ceo_payload: dict[str, Any] | None
    checkpoint_id: str | None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_uuid(value: UUID | str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise ApprovalGateError(f"invalid ticket id {value!r}") from exc


def _config(ticket_id: UUID) -> dict[str, Any]:
    return {
        "configurable": {
            "thread_id": coordinator_thread_id(ticket_id),
            "checkpoint_ns": "",
        }
    }


def _invoke(graph: Any, value: Any, config: dict[str, Any]) -> Any:
    try:
        return graph.invoke(value, config, durability="sync")
    except GraphInterrupt:
        return None


def _interrupt_value(snapshot: Any) -> dict[str, Any] | None:
    interrupts = tuple(getattr(snapshot, "interrupts", ()) or ())
    if not interrupts:
        for task in getattr(snapshot, "tasks", ()) or ():
            interrupts = tuple(getattr(task, "interrupts", ()) or ())
            if interrupts:
                break
    if not interrupts:
        return None
    value = interrupts[0].value
    if not isinstance(value, dict):
        raise ApprovalGateError("CEO interrupt payload is not an object")
    return value


def _trace(
    ticket_id: UUID,
    *,
    node: str,
    actor: str,
    status: str,
    started_at: datetime,
    input_summary: dict[str, Any],
    output_summary: dict[str, Any],
    idempotency_key: str,
) -> dict[str, Any]:
    return append_trace(
        ticket_id=ticket_id,
        department_id=COORDINATOR_SUFFIX,
        thread_id=coordinator_thread_id(ticket_id),
        node=node,
        actor=actor,
        status=status,
        started_at=started_at,
        finished_at=_now(),
        input_summary=input_summary,
        output_summary=output_summary,
        idempotency_key=idempotency_key,
    )


def _money(value: Decimal | str | None) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value)).quantize(Decimal("0.01"))


def compile_coordinator(
    checkpointer: SchemaPinnedSaver,
    *,
    database_url: str,
    chat: ChatFn | None,
):
    """Compile the coordinator on an already opened saver."""

    def assess(state: CoordinatorState) -> dict[str, Any]:
        started = _now()
        ticket_id = _as_uuid(state["ticket_id"])
        view = load_ticket_view(ticket_id)
        digest = state_digest(view)
        trace = _trace(
            ticket_id,
            node="assess",
            actor=AGENT_ID,
            status="completed",
            started_at=started,
            input_summary={"agent": AGENT_ID, "departments": sorted(view.statuses)},
            output_summary={
                "digest": digest,
                "annual_value_usd": None if view.amount_usd is None else format(view.amount_usd, "f"),
                "evaluable": view.evaluable,
            },
            idempotency_key=f"{ticket_id}:coordinator:assess:{digest}",
        )
        return {"digest": digest, "applied_force": False, "traces": [trace]}

    def arbitrate(state: CoordinatorState) -> dict[str, Any]:
        started = _now()
        ticket_id = _as_uuid(state["ticket_id"])
        view = load_ticket_view(ticket_id)
        digest = state.get("digest") or state_digest(view)
        applied = apply_evaluations(
            view,
            digest=digest,
            database_url=database_url,
            chat=chat,
        )
        triggers = latest_records(ticket_id)
        trace = _trace(
            ticket_id,
            node="arbitrate",
            actor=ARBITRATION_ACTOR,
            status="completed",
            started_at=started,
            input_summary={"digest": digest},
            output_summary={
                "applied_force": applied,
                "triggers": [
                    {
                        "trigger_id": row["trigger_id"],
                        "outcome": row["outcome"],
                        "resolution": row["resolution"],
                        "round": row["round"],
                        "arbiter": row["arbiter"],
                        "escalated_to": row["escalated_to"],
                        "reason": (row["evidence"] or {}).get("reason"),
                    }
                    for row in triggers
                ],
            },
            idempotency_key=f"{ticket_id}:coordinator:arbitrate:{digest}",
        )
        return {"applied_force": applied, "traces": [trace]}

    def ceo_gate(state: CoordinatorState) -> dict[str, Any]:
        started = _now()
        ticket_id = _as_uuid(state["ticket_id"])
        view = load_ticket_view(ticket_id)
        evaluation = evaluate_ceo(
            amount_usd=view.amount_usd,
            evaluable=view.evaluable,
            above_threshold=view.above_threshold,
            ceo_decisions=view.ceo_decisions,
        )
        digest = state.get("digest") or state_digest(view)
        amount = None if view.amount_usd is None else format(view.amount_usd, "f")
        waiting = (
            evaluation.outcome == "fired" and evaluation.reason != "ceo rejected"
        )
        if waiting:
            payload = {
                "ticket_id": str(ticket_id),
                "trigger_id": "ceo-threshold",
                "arbiter": CEO_NAME,
                "annual_value_usd": amount,
                "source": view.amount_source,
                "departments_continue": True,
            }
            pause = _trace(
                ticket_id,
                node="ceo_gate",
                actor=AGENT_ID,
                status="interrupted",
                started_at=started,
                input_summary={"digest": digest, "annual_value_usd": amount},
                output_summary={"awaiting": CEO_NAME},
                idempotency_key=f"{ticket_id}:coordinator:ceo_gate:pause:{digest}:{amount}",
            )
            resumed = interrupt(payload)
            if not isinstance(resumed, dict):
                raise ApprovalGateError("CEO resume value must be an object")
            if resumed.get("reopen"):
                reopened = _trace(
                    ticket_id,
                    node="ceo_gate",
                    actor=AGENT_ID,
                    status="completed",
                    started_at=started,
                    input_summary={"digest": digest, "annual_value_usd": amount},
                    output_summary={"reopened": True},
                    idempotency_key=f"{ticket_id}:coordinator:ceo_gate:reopen:{digest}:{amount}",
                )
                return {"traces": [pause, reopened]}
            actor = resumed.get("actor")
            decision = resumed.get("decision")
            if actor != CEO_NAME or decision not in _STORED:
                raise ApprovalGateError("CEO resume was not validated")
            given = _money(resumed.get("annual_value_usd"))
            if given != view.amount_usd:
                raise ApprovalGateError("annual value changed before the CEO decision was stored")
            stored = _STORED[decision]
            record_ceo_decision(
                ticket_id,
                stored,
                comment=resumed.get("comment"),
                annual_value_usd=given,
                idempotency_key=f"ceo:{ticket_id}:{stored}:{amount}",
            )
            done = _trace(
                ticket_id,
                node="ceo_gate",
                actor=CEO_NAME,
                status="completed",
                started_at=started,
                input_summary={"digest": digest, "annual_value_usd": amount},
                output_summary={"decision": stored, "actor": CEO_NAME},
                idempotency_key=f"{ticket_id}:coordinator:ceo_gate:{stored}:{amount}",
            )
            return {"traces": [pause, done]}
        trace = _trace(
            ticket_id,
            node="ceo_gate",
            actor=AGENT_ID,
            status="completed",
            started_at=started,
            input_summary={"digest": digest, "annual_value_usd": amount},
            output_summary={"outcome": evaluation.outcome, "reason": evaluation.reason},
            idempotency_key=f"{ticket_id}:coordinator:ceo_gate:clear:{digest}:{evaluation.outcome}",
        )
        return {"traces": [trace]}

    def readiness(state: CoordinatorState) -> dict[str, Any]:
        started = _now()
        ticket_id = _as_uuid(state["ticket_id"])
        ready, reasons = readiness_reasons(ticket_id)
        digest = state.get("digest") or ""
        trace = _trace(
            ticket_id,
            node="readiness",
            actor=AGENT_ID,
            status="completed",
            started_at=started,
            input_summary={"digest": digest},
            output_summary={"ready": ready, "reasons": reasons},
            idempotency_key=f"{ticket_id}:coordinator:readiness:{digest}:{ready}:{','.join(reasons)}",
        )
        return {"traces": [trace]}

    builder = StateGraph(CoordinatorState)
    builder.add_node("assess", assess)
    builder.add_node("arbitrate", arbitrate)
    builder.add_node("ceo_gate", ceo_gate)
    builder.add_node("readiness", readiness)
    builder.add_edge(START, "assess")
    builder.add_edge("assess", "arbitrate")
    builder.add_edge("arbitrate", "ceo_gate")
    builder.add_edge("ceo_gate", "readiness")
    builder.add_edge("readiness", END)
    return builder.compile(checkpointer=checkpointer)


def _result(ticket_id: UUID, snapshot: Any) -> CoordinatorResult:
    ready, reasons = readiness_reasons(ticket_id)
    values = dict(getattr(snapshot, "values", None) or {})
    configurable = (getattr(snapshot, "config", None) or {}).get("configurable") or {}
    payload = _interrupt_value(snapshot)
    return CoordinatorResult(
        ticket_id=str(ticket_id),
        thread_id=coordinator_thread_id(ticket_id),
        ready=ready,
        reasons=reasons,
        triggers=latest_records(ticket_id),
        interrupted=payload is not None,
        applied_force=bool(values.get("applied_force")),
        ceo_payload=payload,
        checkpoint_id=configurable.get("checkpoint_id"),
    )


def _done_result(ticket: UUID) -> CoordinatorResult:
    ready, reasons = readiness_reasons(ticket)
    return CoordinatorResult(
        ticket_id=str(ticket),
        thread_id=coordinator_thread_id(ticket),
        ready=ready,
        reasons=reasons,
        triggers=latest_records(ticket),
        interrupted=False,
        applied_force=False,
        ceo_payload=None,
        checkpoint_id=None,
    )


def _finish(ticket: UUID, result: CoordinatorResult, database_url: str) -> CoordinatorResult:
    """Store the final document when stored readiness is clear."""
    if result.ready:
        from data.pipelines.rfp_approval.synthesize import complete_if_ready

        complete_if_ready(ticket, database_url=database_url)
    return result


def run_coordinator(
    ticket_id: UUID | str,
    *,
    database_url: str,
    chat: ChatFn | None = None,
) -> CoordinatorResult:
    """Run assessment, arbitration, the CEO gate, and readiness.

    A second call with the same stored state does not add arbitration rows.
    Department approval threads are left to their own checkpoints. When the
    stored checklist is clear, the final document is written and the ticket
    becomes ``done``. A ticket already ``done`` is not coordinated again.
    """
    ticket = _as_uuid(ticket_id)
    if ticket_status(ticket) == "done":
        return _done_result(ticket)
    config = _config(ticket)
    guard = max_arbitration_rounds() * 4 + 3
    result: CoordinatorResult | None = None

    def finish(value: CoordinatorResult) -> CoordinatorResult:
        return _finish(ticket, value, database_url)

    for _ in range(guard):
        with open_checkpointer(database_url) as saver:
            graph = compile_coordinator(saver, database_url=database_url, chat=chat)
            snapshot = graph.get_state(config)
            view = load_ticket_view(ticket)
            digest = state_digest(view)
            if (
                snapshot.created_at is not None
                and _interrupt_value(snapshot) is not None
                and not (snapshot.values or {}).get("applied_force")
                and (snapshot.values or {}).get("digest") == digest
            ):
                return finish(_result(ticket, snapshot))
            if _interrupt_value(snapshot) is not None:
                _invoke(graph, Command(resume={"reopen": True}), config)
            _invoke(graph, {"ticket_id": str(ticket)}, config)
            result = _result(ticket, graph.get_state(config))
        if result.interrupted and not result.applied_force:
            return finish(result)
        if result.applied_force:
            continue
        return finish(result)
    if result is None:
        raise ApprovalGateError("coordinator did not run")
    return finish(result)


def submit_ceo_decision(
    ticket_id: UUID | str,
    decision: str,
    actor: str,
    *,
    annual_value_usd: Decimal,
    comment: str | None = None,
    database_url: str,
    chat: ChatFn | None = None,
) -> CoordinatorResult:
    """Resume the CEO interrupt after the actor and the amount are checked."""
    if actor != CEO_NAME:
        raise ApprovalGateError(
            f"actor {actor!r} cannot decide the CEO gate; authority is {CEO_NAME}"
        )
    if decision not in _STORED:
        raise ApprovalGateError("CEO decision must be approve or reject")
    ticket = _as_uuid(ticket_id)
    ensure_ticket_mutable(ticket)
    given = _money(annual_value_usd)
    config = _config(ticket)
    with open_checkpointer(database_url) as saver:
        graph = compile_coordinator(saver, database_url=database_url, chat=chat)
        snapshot = graph.get_state(config)
        payload = _interrupt_value(snapshot)
        if payload is None:
            raise ApprovalGateError("CEO gate is not awaiting a decision")
        current = _money(payload.get("annual_value_usd"))
        view = load_ticket_view(ticket)
        if given != current or given != view.amount_usd:
            raise ApprovalGateError(
                "annual value changed; the earlier CEO approval does not apply"
            )
        _invoke(
            graph,
            Command(
                resume={
                    "decision": decision,
                    "actor": actor,
                    "comment": comment,
                    "annual_value_usd": format(given, "f") if given is not None else None,
                }
            ),
            config,
        )
    return run_coordinator(ticket, database_url=database_url, chat=chat)
