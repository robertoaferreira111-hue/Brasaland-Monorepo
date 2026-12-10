"""Department approval graph.

One compiled graph per department thread. The thread id is
``rfp-{ticket_id}:{department_id}``. The graph pauses on ``interrupt``
before any section is approved. ``resume_approval`` continues that same
checkpoint with ``Command(resume=...)``.

Nodes and edges:

    START -> present -> apply_decision -> END
                                    \\-> regenerate -> present

``apply_decision`` returns ``finish`` to end the branch, or ``regenerate``
to draft again and interrupt.

``present`` is the only interrupt. ``apply_decision`` writes through
``decisions.py``. ``regenerate`` calls the Part 2 generator and evaluators
for this department, then ``present`` interrupts again. A configured cap
stops further regeneration and sets ``change_limit_reached``.

``start_approval`` and ``resume_approval`` are the entry points. A rejection
ends that department's branch with ``phase='rejected'`` and ``blocking=True``.
The ticket stays ``waiting_for_approval`` until the coordinator reports it
ready, which stores the final document and sets ``done``. Other departments
are not updated by one department's decision.

``force_department_changes`` is the arbitration path. It does not impersonate
the owner and it does not consume the owner's change-round cap.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import UUID

import psycopg
from langgraph.errors import GraphInterrupt
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlmodel import select
from typing_extensions import TypedDict

from data.pipelines.rfp_approval.checkpointer import SchemaPinnedSaver, open_checkpointer
from data.pipelines.rfp_approval.config import ARBITRATION_ACTOR
from data.pipelines.rfp_approval.config import max_change_rounds as configured_change_rounds
from data.pipelines.rfp_approval.decisions import (
    department_decision_key,
    record_arbitration_decision,
    record_department_decision,
)
from data.pipelines.rfp_approval.facts import refresh_section_facts
from data.pipelines.rfp_approval.regenerate import regenerate_department
from data.pipelines.rfp_approval.threads import department_thread_id
from data.pipelines.rfp_approval.trace import (
    AGENT_ID,
    append_trace,
    draft_marker,
    resume_trace_key,
    trace_key,
)
from data.pipelines.rfp_intake.constants import DEPARTMENTS, assert_department_id
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
from data.pipelines.rfp_response.generators.plumbing import ChatFn

DECISIONS = ("approve", "reject", "request_changes")
_STORED = {
    "approve": "approved",
    "reject": "rejected",
    "request_changes": "changes_requested",
}


class ApprovalGateError(ValueError):
    """The decision was rejected before the checkpoint or the database changed."""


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


class ApprovalState(TypedDict, total=False):
    ticket_id: str
    department_id: str
    owner: str
    draft: str
    evaluation: dict[str, Any]
    change_rounds: int
    change_limit_reached: bool
    phase: str
    blocking: bool
    decision: str
    actor: str
    comment: str | None
    decision_key: str
    forced: bool
    trigger_id: str | None
    arbiter: str | None
    regeneration_error: str | None
    traces: Annotated[list[dict[str, Any]], _append_traces]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _draft_hash(draft: str | None) -> str:
    return hashlib.sha256((draft or "").encode()).hexdigest()


@dataclass(frozen=True)
class DepartmentPause:
    """Where one department thread stopped, or how it finished."""

    ticket_id: str
    department_id: str
    owner: str
    thread_id: str
    phase: str
    approval_status: str | None
    blocking: bool
    interrupted: bool
    checkpoint_id: str | None
    change_rounds: int
    change_limit_reached: bool
    payload: dict[str, Any] | None


def compile_approval_graph(
    checkpointer: SchemaPinnedSaver,
    *,
    chat: ChatFn | None,
    max_change_rounds: int,
):
    """Compile the department graph on an already opened saver."""

    def present(state: ApprovalState) -> dict[str, Any]:
        started = _now()
        evaluation = dict(state.get("evaluation") or {})
        draft = state.get("draft") or ""
        rounds = int(state.get("change_rounds") or 0)
        payload = {
            "ticket_id": state["ticket_id"],
            "department_id": state["department_id"],
            "owner": state["owner"],
            "draft": draft,
            "evaluation": evaluation,
            "needs_human_review": bool(evaluation.get("needs_human_review")),
            "change_rounds": rounds,
            "change_limit_reached": bool(state.get("change_limit_reached")),
            "regeneration_error": state.get("regeneration_error"),
        }
        pause = _write_trace(
            state,
            node="present",
            actor=state["owner"],
            status="interrupted",
            started_at=started,
            finished_at=_now(),
            input_summary={
                "agent": AGENT_ID,
                **draft_marker(draft),
                "change_rounds": rounds,
                "needs_human_review": bool(evaluation.get("needs_human_review")),
                "change_limit_reached": bool(state.get("change_limit_reached")),
            },
            output_summary={"awaiting": state["owner"]},
            idempotency_key=trace_key(
                state["ticket_id"],
                state["department_id"],
                "present",
                "pause",
                rounds,
                _draft_hash(draft),
            ),
        )
        resumed = interrupt(payload)
        if not isinstance(resumed, dict):
            raise ApprovalGateError("resume value must be a decision object")
        decision = resumed.get("decision")
        actor = resumed.get("actor")
        comment = resumed.get("comment")
        forced = bool(resumed.get("forced"))
        resume_row = _write_trace(
            state,
            node="present",
            actor=str(actor or state["owner"]),
            status="completed",
            started_at=started,
            finished_at=_now(),
            input_summary={"agent": AGENT_ID, **draft_marker(draft), "change_rounds": rounds},
            output_summary={"decision": decision, "actor": actor, "comment": comment},
            idempotency_key=resume_trace_key(
                state["ticket_id"],
                state["department_id"],
                rounds,
                _draft_hash(draft),
                decision,
                comment if isinstance(comment, str) else None,
            ),
        )
        return {
            "decision": decision,
            "actor": actor,
            "comment": comment,
            "forced": forced,
            "trigger_id": resumed.get("trigger_id") if forced else None,
            "arbiter": resumed.get("arbiter") if forced else None,
            "traces": [pause, resume_row],
        }

    def apply_decision(state: ApprovalState) -> dict[str, Any]:
        started = _now()
        decision = state["decision"]
        stored = _STORED[decision]
        key = department_decision_key(
            UUID(state["ticket_id"]),
            state["department_id"],
            stored,
            comment=state.get("comment"),
            draft=state.get("draft") or "",
            change_rounds=int(state.get("change_rounds") or 0),
        )
        if state.get("forced"):
            key = f"arbitration:{state.get('trigger_id')}:{key}"
            record_arbitration_decision(
                UUID(state["ticket_id"]),
                state["department_id"],
                str(state.get("comment") or ""),
                trigger_id=str(state.get("trigger_id") or ""),
                arbiter=str(state.get("arbiter") or ""),
                idempotency_key=key,
            )
        else:
            record_department_decision(
                UUID(state["ticket_id"]),
                state["department_id"],
                stored,
                state["actor"],
                comment=state.get("comment"),
                idempotency_key=key,
            )
        trace = _write_trace(
            state,
            node="apply_decision",
            actor=state["actor"],
            status="completed",
            started_at=started,
            finished_at=_now(),
            input_summary={
                "decision": decision,
                "actor": state["actor"],
                "comment": state.get("comment"),
                **draft_marker(state.get("draft") or ""),
            },
            output_summary={"stored_decision": stored, "idempotency_key": key},
            idempotency_key=trace_key(
                state["ticket_id"], state["department_id"], "apply", key
            ),
        )
        if decision == "approve":
            return {
                "phase": "approved",
                "blocking": False,
                "decision_key": key,
                "regeneration_error": None,
                "traces": [trace],
            }
        if decision == "reject":
            return {
                "phase": "rejected",
                "blocking": True,
                "decision_key": key,
                "regeneration_error": None,
                "traces": [trace],
            }
        return {
            "phase": "changes_requested",
            "blocking": False,
            "decision_key": key,
            "regeneration_error": None,
            "traces": [trace],
        }

    def route_after_decision(state: ApprovalState) -> str:
        if state.get("phase") in {"approved", "rejected"}:
            return "finish"
        return "regenerate"

    def regenerate(state: ApprovalState) -> dict[str, Any]:
        started = _now()
        rounds = int(state.get("change_rounds") or 0)
        forced = bool(state.get("forced"))
        if not forced and rounds >= max_change_rounds:
            trace = _write_trace(
                state,
                node="regenerate",
                actor=AGENT_ID,
                status="completed",
                started_at=started,
                finished_at=_now(),
                input_summary={
                    "change_rounds": rounds,
                    **draft_marker(state.get("draft") or ""),
                },
                output_summary={"change_limit_reached": True, "regenerated": False},
                idempotency_key=trace_key(
                    state["ticket_id"],
                    state["department_id"],
                    "regenerate",
                    "limit",
                    rounds,
                    _draft_hash(state.get("draft") or ""),
                ),
            )
            return {
                "change_limit_reached": True,
                "phase": "awaiting",
                "traces": [trace],
            }
        try:
            markdown, evaluation = regenerate_department(
                UUID(state["ticket_id"]),
                state["department_id"],
                comment=state.get("comment") or "",
                previous_draft=state.get("draft") or "",
                chat=chat,
            )
        except Exception as exc:  # noqa: BLE001 — surface failure to the approval UI
            message = str(exc).strip() or type(exc).__name__
            if len(message) > 500:
                message = message[:497] + "..."
            trace = _write_trace(
                state,
                node="regenerate",
                actor=AGENT_ID,
                status="failed",
                started_at=started,
                finished_at=_now(),
                input_summary={
                    "change_rounds": rounds,
                    "comment": state.get("comment"),
                    "forced": forced,
                    **draft_marker(state.get("draft") or ""),
                },
                output_summary={
                    "regenerated": False,
                    "error": message,
                },
                idempotency_key=trace_key(
                    state["ticket_id"],
                    state["department_id"],
                    "regenerate",
                    "failed",
                    rounds,
                    _draft_hash(state.get("draft") or ""),
                    message[:64],
                ),
            )
            return {
                "phase": "awaiting",
                "regeneration_error": message,
                "forced": False,
                "trigger_id": None,
                "arbiter": None,
                "traces": [trace],
            }
        if not forced:
            rounds += 1
        trace = _write_trace(
            state,
            node="regenerate",
            actor=AGENT_ID,
            status="completed",
            started_at=started,
            finished_at=_now(),
            input_summary={
                "change_rounds": rounds - (0 if forced else 1),
                "comment": state.get("comment"),
                "forced": forced,
                **draft_marker(state.get("draft") or ""),
            },
            output_summary={
                "regenerated": True,
                "change_rounds": rounds,
                "forced": forced,
                **draft_marker(markdown),
                "needs_human_review": bool(evaluation.get("needs_human_review")),
            },
            idempotency_key=trace_key(
                state["ticket_id"],
                state["department_id"],
                "regenerate",
                "forced" if forced else rounds,
                _draft_hash(markdown),
            ),
        )
        return {
            "draft": markdown,
            "evaluation": evaluation,
            "change_rounds": rounds,
            "change_limit_reached": rounds >= max_change_rounds,
            "phase": "awaiting",
            "regeneration_error": None,
            "forced": False,
            "trigger_id": None,
            "arbiter": None,
            "traces": [trace],
        }

    builder = StateGraph(ApprovalState)
    builder.add_node("present", present)
    builder.add_node("apply_decision", apply_decision)
    builder.add_node("regenerate", regenerate)
    builder.add_edge(START, "present")
    builder.add_edge("present", "apply_decision")
    builder.add_conditional_edges(
        "apply_decision",
        route_after_decision,
        {"finish": END, "regenerate": "regenerate"},
    )
    builder.add_edge("regenerate", "present")
    return builder.compile(checkpointer=checkpointer)


def _write_trace(
    state: ApprovalState,
    *,
    node: str,
    actor: str,
    status: str,
    started_at: datetime,
    finished_at: datetime,
    input_summary: dict[str, Any],
    output_summary: dict[str, Any],
    idempotency_key: str,
) -> dict[str, Any]:
    return append_trace(
        ticket_id=UUID(state["ticket_id"]),
        department_id=state["department_id"],
        thread_id=department_thread_id(state["ticket_id"], state["department_id"]),
        node=node,
        actor=actor,
        status=status,
        started_at=started_at,
        finished_at=finished_at,
        input_summary=input_summary,
        output_summary=output_summary,
        idempotency_key=idempotency_key,
    )


def _advisory_keys(ticket_id: UUID) -> tuple[int, int]:
    def _signed(value: int) -> int:
        value &= 0xFFFFFFFF
        if value >= 0x80000000:
            value -= 0x100000000
        return value

    raw = ticket_id.int
    return _signed(raw >> 64), _signed(raw & 0xFFFFFFFF)


@contextmanager
def _ticket_start_lock(database_url: str, ticket_id: UUID):
    """Serialize ``start_approval`` for one ticket. Other tickets use other keys."""
    key1, key2 = _advisory_keys(ticket_id)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("select pg_advisory_lock(%s, %s)", (key1, key2))
        try:
            yield
        finally:
            conn.execute("select pg_advisory_unlock(%s, %s)", (key1, key2))


def start_approval(
    ticket_id: UUID | str,
    *,
    database_url: str,
    chat: ChatFn | None = None,
    max_change_rounds: int | None = None,
    on_department_enter: Callable[[str], None] | None = None,
) -> list[DepartmentPause]:
    """Move the ticket to ``waiting_for_approval`` and pause each active department.

    A second call returns the existing pauses. It does not write another
    decision or another checkpoint. Overlapping calls for the same ticket
    take one Postgres advisory lock for the whole start. Calls for different
    tickets do not share that lock. Departments inside one start run
    concurrently, each on its own checkpointer connection.
    """
    ticket = _as_uuid(ticket_id)
    from data.pipelines.rfp_approval.decisions import ensure_ticket_mutable

    ensure_ticket_mutable(ticket)
    limit = _limit(max_change_rounds)
    with _ticket_start_lock(database_url, ticket):
        pauses = _start_locked(
            ticket,
            database_url=database_url,
            chat=chat,
            limit=limit,
            on_department_enter=on_department_enter,
        )
        from data.pipelines.rfp_approval.coordinator import run_coordinator

        run_coordinator(ticket, database_url=database_url, chat=chat)
    return pauses


def _start_locked(
    ticket: UUID,
    *,
    database_url: str,
    chat: ChatFn | None,
    limit: int,
    on_department_enter: Callable[[str], None] | None,
) -> list[DepartmentPause]:
    departments = _enter_waiting(ticket)
    pauses: dict[str, DepartmentPause] = {}

    def _one(department_id: str) -> DepartmentPause:
        return _ensure_paused(
            ticket,
            department_id,
            database_url=database_url,
            chat=chat,
            limit=limit,
            on_department_enter=on_department_enter,
        )

    with ThreadPoolExecutor(max_workers=len(departments)) as pool:
        futures = {pool.submit(_one, department_id): department_id for department_id in departments}
        for future in as_completed(futures):
            department_id = futures[future]
            pauses[department_id] = future.result()
    return [pauses[department_id] for department_id in departments]


def resume_approval(
    ticket_id: UUID | str,
    department_id: str,
    decision: str,
    actor: str,
    *,
    comment: str | None = None,
    database_url: str,
    chat: ChatFn | None = None,
    max_change_rounds: int | None = None,
) -> DepartmentPause:
    """Continue one paused department with a human decision.

    Validation runs before ``Command(resume=...)``. An invalid decision
    raises ``ApprovalGateError`` and does not write a checkpoint or a row.
    """
    ticket = _as_uuid(ticket_id)
    from data.pipelines.rfp_approval.decisions import ensure_ticket_mutable

    ensure_ticket_mutable(ticket)
    department = _validate_decision(department_id, decision, actor, comment)
    limit = _limit(max_change_rounds)
    config = _thread_config(ticket, department)
    with open_checkpointer(database_url) as saver:
        graph = compile_approval_graph(saver, chat=chat, max_change_rounds=limit)
        snapshot = graph.get_state(config)
        payload = _interrupt_payload(snapshot)
        if payload is None:
            raise ApprovalGateError(
                f"{department} is not awaiting a decision"
            )
        if decision == "request_changes" and payload.get("change_limit_reached"):
            raise ApprovalGateError(
                "change-request limit reached; approve or reject"
            )
        _invoke(
            graph,
            Command(
                resume={
                    "decision": decision,
                    "actor": actor,
                    "comment": comment,
                    "forced": False,
                }
            ),
            config,
        )
        pause = _pause_from(ticket, department, graph.get_state(config))
    from data.pipelines.rfp_approval.coordinator import run_coordinator

    run_coordinator(ticket, database_url=database_url, chat=chat)
    return pause


def force_department_changes(
    ticket_id: UUID | str,
    department_id: str,
    *,
    comment: str,
    trigger_id: str,
    arbiter: str,
    database_url: str,
    chat: ChatFn | None = None,
    max_change_rounds: int | None = None,
) -> DepartmentPause:
    """Force ``request_changes`` on one department thread.

    An interrupted thread is resumed. An approved thread is re-entered from
    ``present`` without consuming ``change_rounds``. A rejected thread is
    left as the human recorded it.
    """
    ticket = _as_uuid(ticket_id)
    from data.pipelines.rfp_approval.decisions import ensure_ticket_mutable

    ensure_ticket_mutable(ticket)
    department = assert_department_id(department_id)
    if not (isinstance(comment, str) and comment.strip()):
        raise ApprovalGateError("forced request_changes requires feedback")
    if _approval_status(ticket, department) == "rejected":
        with open_checkpointer(database_url) as saver:
            graph = compile_approval_graph(
                saver, chat=chat, max_change_rounds=_limit(max_change_rounds)
            )
            return _pause_from(
                ticket, department, graph.get_state(_thread_config(ticket, department))
            )
    limit = _limit(max_change_rounds)
    config = _thread_config(ticket, department)
    payload = {
        "decision": "request_changes",
        "actor": ARBITRATION_ACTOR,
        "comment": comment,
        "forced": True,
        "trigger_id": trigger_id,
        "arbiter": arbiter,
    }
    with open_checkpointer(database_url) as saver:
        graph = compile_approval_graph(saver, chat=chat, max_change_rounds=limit)
        snapshot = graph.get_state(config)
        if snapshot.created_at is None:
            raise ApprovalGateError(f"{department} has no approval thread")
        if _interrupt_payload(snapshot) is not None:
            _invoke(graph, Command(resume=payload), config)
        else:
            graph.update_state(config, payload, as_node="present")
            _invoke(graph, None, config)
        return _pause_from(ticket, department, graph.get_state(config))


def _ensure_paused(
    ticket_id: UUID,
    department_id: str,
    *,
    database_url: str,
    chat: ChatFn | None,
    limit: int,
    on_department_enter: Callable[[str], None] | None,
) -> DepartmentPause:
    config = _thread_config(ticket_id, department_id)
    with open_checkpointer(database_url) as saver:
        graph = compile_approval_graph(saver, chat=chat, max_change_rounds=limit)
        snapshot = graph.get_state(config)
        if snapshot.created_at is None:
            if on_department_enter is not None:
                on_department_enter(department_id)
            _invoke(graph, _initial_state(ticket_id, department_id, limit), config)
            snapshot = graph.get_state(config)
        return _pause_from(ticket_id, department_id, snapshot)


def _initial_state(ticket_id: UUID, department_id: str, limit: int) -> ApprovalState:
    with session() as db:
        section = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        evaluation = dict(section.evaluation_results or {})
        refresh_section_facts(ticket_id, department_id)
        return {
            "ticket_id": str(ticket_id),
            "department_id": department_id,
            "owner": DEPARTMENTS[department_id].owner,
            "draft": section.draft_content or "",
            "evaluation": evaluation,
            "change_rounds": 0,
            "change_limit_reached": limit == 0,
            "phase": "awaiting",
            "blocking": False,
        }


def _enter_waiting(ticket_id: UUID) -> list[str]:
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        active = _active_departments(ticket, meta, sections)
        if ticket.status in {"under_evaluation", "needs_human_review"}:
            ticket.set_part3_status("waiting_for_approval")
            db.add(ticket)
            db.commit()
        elif ticket.status != "waiting_for_approval":
            raise ApprovalGateError(
                f"cannot start approval from status {ticket.status!r}"
            )
        return active


def _active_departments(
    ticket: Ticket,
    meta: RfpMetadata | None,
    sections: list[DepartmentSection],
) -> list[str]:
    payload = dict(ticket.synthesizer_payload or {})
    needed = list(
        (meta.departments_needed if meta is not None else None)
        or payload.get("departments_needed")
        or []
    )
    present = {row.department_id for row in sections}
    if needed:
        active = [str(item) for item in needed if str(item) in present]
    else:
        active = [
            row.department_id
            for row in sections
            if row.draft_content or row.evaluation_results
        ]
    known = []
    for department_id in active:
        assert_department_id(department_id)
        if department_id not in known:
            known.append(department_id)
    if not known:
        raise ApprovalGateError("ticket has no active department sections")
    return known


def _pause_from(ticket_id: UUID, department_id: str, snapshot: Any) -> DepartmentPause:
    payload = _interrupt_payload(snapshot)
    values = dict(snapshot.values or {})
    interrupted = payload is not None
    phase = "awaiting" if interrupted else str(values.get("phase") or "")
    blocking = phase == "rejected" or bool(values.get("blocking"))
    if interrupted:
        change_rounds = int(payload.get("change_rounds") or 0)
        limit_reached = bool(payload.get("change_limit_reached"))
        owner = str(payload.get("owner") or DEPARTMENTS[department_id].owner)
    else:
        change_rounds = int(values.get("change_rounds") or 0)
        limit_reached = bool(values.get("change_limit_reached"))
        owner = str(values.get("owner") or DEPARTMENTS[department_id].owner)
    configurable = (snapshot.config or {}).get("configurable") or {}
    return DepartmentPause(
        ticket_id=str(ticket_id),
        department_id=department_id,
        owner=owner,
        thread_id=department_thread_id(ticket_id, department_id),
        phase=phase,
        approval_status=_approval_status(ticket_id, department_id),
        blocking=blocking and phase == "rejected",
        interrupted=interrupted,
        checkpoint_id=configurable.get("checkpoint_id"),
        change_rounds=change_rounds,
        change_limit_reached=limit_reached,
        payload=payload,
    )


def _approval_status(ticket_id: UUID, department_id: str) -> str | None:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        return row.approval_status


def _interrupt_payload(snapshot: Any) -> dict[str, Any] | None:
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
        raise ApprovalGateError("interrupt payload is not a decision context")
    return value


def _validate_decision(
    department_id: str,
    decision: str,
    actor: str,
    comment: str | None,
) -> str:
    department = assert_department_id(department_id)
    if decision not in DECISIONS:
        raise ApprovalGateError(
            f"invalid decision {decision!r}; expected approve, reject, or request_changes"
        )
    owner = DEPARTMENTS[department].owner
    if actor != owner:
        raise ApprovalGateError(
            f"actor {actor!r} cannot decide for {department}; owner is {owner}"
        )
    if decision == "request_changes" and not (
        isinstance(comment, str) and comment.strip()
    ):
        raise ApprovalGateError("request_changes requires a non-empty comment")
    return department


def _thread_config(ticket_id: UUID, department_id: str) -> dict[str, Any]:
    return {
        "configurable": {
            "thread_id": department_thread_id(ticket_id, department_id),
            "checkpoint_ns": "",
        }
    }


def _invoke(graph: Any, value: Any, config: dict[str, Any]) -> Any:
    try:
        return graph.invoke(value, config, durability="sync")
    except GraphInterrupt:
        return None


def _limit(max_change_rounds: int | None) -> int:
    limit = configured_change_rounds() if max_change_rounds is None else max_change_rounds
    if limit < 0:
        raise ValueError("max_change_rounds must be >= 0")
    return limit


def _as_uuid(value: UUID | str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise ApprovalGateError(f"invalid ticket id {value!r}") from exc
