"""Pending proposal decisions.

These tests use an in-memory repository. They are not PostgreSQL evidence.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

import data.pipelines.rag as rag  # noqa: E402

from services.agent.graph import agent_graph  # noqa: E402
from services.agent.memory.decisions import DecisionStore  # noqa: E402
from services.agent.memory.models import Batch, InvalidMemory, MemoryUnavailable  # noqa: E402
from services.agent.memory.proposals import ProposalStore  # noqa: E402
from services.agent.tracing import invoke_config  # noqa: E402

_NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


class DictWorld:
    """Shared proposals and memories. Not a database."""

    def __init__(self) -> None:
        self.proposals: dict[str, dict[str, Any]] = {}
        self.rows: dict[str, dict[str, Any]] = {}
        self.audits: list[dict[str, Any]] = []
        self.decisions: list[dict[str, Any]] = []
        self.fail = False
        self.fail_stage: str | None = None

    def find_pending(self, session_id: str, now: datetime) -> dict[str, Any] | None:
        self._guard()
        rows = [
            dict(row)
            for row in self.proposals.values()
            if row["session_id"] == session_id
            and row["status"] == "pending"
            and row["pending_until"] > now
        ]
        if len(rows) > 1:
            raise MemoryUnavailable("pending proposal conflict")
        return rows[0] if rows else None

    def find_proposal(self, session_id: str, proposal_id: str) -> dict[str, Any] | None:
        self._guard()
        row = self.proposals.get(str(proposal_id))
        if row is None or row["session_id"] != session_id:
            return None
        return dict(row)

    def find_memory_for_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        self._guard()
        found = [
            dict(row)
            for row in self.rows.values()
            if str(row.get("proposal_id")) == str(proposal_id)
        ]
        if not found:
            return None
        return sorted(found, key=lambda item: int(item["version"]))[-1]

    def find_active(
        self, location_key: str, category: str, subject_key: str
    ) -> dict[str, Any] | None:
        self._guard()
        for row in self.rows.values():
            if (
                row["status"] == "active"
                and row["expires_at"] is None
                and row["location_key"] == location_key
                and row["category"] == category
                and row["subject_key"] == subject_key
            ):
                return dict(row)
        return None

    def get(self, memory_id: str) -> dict[str, Any] | None:
        self._guard()
        row = self.rows.get(str(memory_id))
        return None if row is None else dict(row)

    def discard_expired(self, session_id: str, now: datetime) -> None:
        self._guard()
        for row in self.proposals.values():
            if (
                row["session_id"] == session_id
                and row["status"] == "pending"
                and row["pending_until"] <= now
            ):
                row["status"] = "discarded"
                row["updated_at"] = now
                self.audits.append(
                    {
                        "event_type": "pending_expired",
                        "proposal_id": row["proposal_id"],
                        "reason_code": "pending_expired",
                        "session_id": session_id,
                    }
                )

    def insert_pending(self, proposal: dict[str, Any], audit: dict[str, Any]) -> None:
        self._guard()
        if any(
            row["session_id"] == proposal["session_id"] and row["status"] == "pending"
            for row in self.proposals.values()
        ):
            raise MemoryUnavailable("pending_exists")
        self.proposals[str(proposal["proposal_id"])] = dict(proposal)
        self.audits.append(dict(audit))

    def insert_audit(self, audit: dict[str, Any]) -> None:
        self._guard()
        self.audits.append(dict(audit))

    def commit(self, batch: Batch) -> None:
        self._guard()
        proposals = {key: dict(value) for key, value in self.proposals.items()}
        rows = {key: dict(value) for key, value in self.rows.items()}
        decisions = list(self.decisions)
        audits = list(self.audits)
        for row in batch.proposal_updates:
            current = proposals.get(str(row["proposal_id"]))
            if (
                current is None
                or current["session_id"] != row["session_id"]
                or current["status"] != row["expected_status"]
            ):
                raise MemoryUnavailable("proposal status was not updated")
            current["status"] = row["status"]
            current["updated_at"] = row["updated_at"]
        for row in batch.proposals:
            proposals[str(row["proposal_id"])] = dict(row)
        for row in batch.decisions:
            decisions.append(dict(row))
        for row in batch.supersede:
            current = rows.get(str(row["memory_id"]))
            if current is None or current["status"] != "active":
                raise MemoryUnavailable("active row was not updated")
            current["status"] = "superseded"
            current["superseded_by_memory_id"] = row["superseded_by_memory_id"]
            current["updated_at"] = row["updated_at"]
        for row in batch.memories:
            for current in rows.values():
                if (
                    current["status"] == "active"
                    and current["expires_at"] is None
                    and current["location_key"] == row["location_key"]
                    and current["category"] == row["category"]
                    and current["subject_key"] == row["subject_key"]
                ):
                    raise MemoryUnavailable("constraint")
            rows[str(row["memory_id"])] = dict(row)
        audits.extend(dict(row) for row in batch.audits)
        if self.fail_stage == "audit":
            raise MemoryUnavailable("audit_failed")
        self.proposals = proposals
        self.rows = rows
        self.decisions = decisions
        self.audits = audits

    def _guard(self) -> None:
        if self.fail:
            raise MemoryUnavailable("storage_unavailable")


def _pending(world: DictWorld, **overrides: object) -> dict[str, Any]:
    proposals = ProposalStore(world, None)
    result = proposals.consider(
        session_id=str(overrides.pop("session_id", "session-1")),
        origin_trace_id=str(overrides.pop("origin_trace_id", "trace-1")),
        question=str(
            overrides.pop(
                "question",
                "At El Poblado the vegetable supplier delivers on Wednesday.",
            )
        ),
        candidate={
            "location": overrides.pop("location", "El Poblado"),
            "category": overrides.pop("category", "suppliers"),
            "subject": overrides.pop("subject", "vegetable supplier"),
            "fact_text": overrides.pop(
                "fact_text", "The vegetable supplier delivers on Wednesday."
            ),
            "rationale": "Manager correction.",
            "verification_ref": overrides.pop("verification_ref", None),
        },
        answer="Noted.",
    )
    assert result.saved and result.proposal is not None
    return world.proposals[result.proposal["proposal_id"]]


def _decide(world: DictWorld, question: str, action: str, **kwargs: object) -> Any:
    return DecisionStore(world).decide(
        session_id=str(kwargs.pop("session_id", "session-1")),
        origin_trace_id=str(kwargs.pop("origin_trace_id", "trace-decide")),
        question=question,
        answer=str(kwargs.pop("answer", "Understood.")),
        action=action,
        revision=kwargs.pop("revision", None),  # type: ignore[arg-type]
        claimed_proposal_id=kwargs.pop("claimed_proposal_id", None),  # type: ignore[arg-type]
    )


def test_explicit_english_and_spanish_approval_create_one_unverified_memory() -> None:
    world = DictWorld()
    _pending(world)
    english = _decide(world, "Yes, remember that.", "approve")
    assert english.outcome == "approved"
    assert "I saved that" in english.answer
    assert english.proposal is None
    assert len(world.rows) == 1
    memory = next(iter(world.rows.values()))
    assert memory["verification_status"] == "unverified"
    assert memory["status"] == "active"
    assert memory["fact_text"].endswith("Wednesday.")
    assert world.proposals[memory["proposal_id"]]["status"] == "approved"
    again = _decide(world, "Yes, remember that.", "approve")
    assert again.outcome in {"ignored", "duplicate_noop"}
    assert len([row for row in world.rows.values() if row["status"] == "active"]) == 1

    spanish_world = DictWorld()
    _pending(
        spanish_world,
        session_id="session-es",
        question="En El Poblado el proveedor de verduras entrega los miércoles.",
        fact_text="El proveedor de verduras entrega los miércoles.",
    )
    spanish = _decide(
        spanish_world,
        "Sí, recuérdalo.",
        "approve",
        session_id="session-es",
        answer="De acuerdo.",
    )
    assert spanish.outcome == "approved"
    assert "Guardé ese dato" in spanish.answer
    assert next(iter(spanish_world.rows.values()))["verification_status"] == "unverified"


def test_bare_yes_or_si_leaves_the_proposal_pending() -> None:
    world = DictWorld()
    pending = _pending(world)
    bare = _decide(world, "yes", "approve")
    assert bare.outcome == "ambiguous"
    assert bare.proposal is not None
    assert world.proposals[pending["proposal_id"]]["status"] == "pending"
    assert world.rows == {}
    spanish = _decide(world, "sí", "approve")
    assert spanish.outcome == "ambiguous"
    assert "Should I remember that proposal" in spanish.answer or "¿Debo recordar" in spanish.answer


def test_reject_edit_and_ambiguous_do_not_write_active_memory() -> None:
    world = DictWorld()
    pending = _pending(world)
    rejected = _decide(world, "No, don't remember that.", "reject")
    assert rejected.outcome == "rejected"
    assert world.rows == {}
    assert world.proposals[pending["proposal_id"]]["status"] == "rejected"
    assert "I will not save" in rejected.answer
    assert pending["proposed_text"] not in str(world.audits)

    edited_world = DictWorld()
    original = _pending(edited_world)
    edited = _decide(
        edited_world,
        "Edit that to Thursday.",
        "edit",
        revision={
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "vegetable supplier",
            "fact_text": "The vegetable supplier delivers on Thursday.",
            "rationale": "Manager edit.",
        },
    )
    assert edited.outcome == "edited"
    assert edited.proposal is not None
    assert edited.proposal["proposed_content"].endswith("Thursday.")
    assert edited.proposal["verification_status"] == "unverified"
    assert edited_world.proposals[original["proposal_id"]]["status"] == "edited"
    assert edited_world.rows == {}
    assert edited.proposal["proposal_id"] != original["proposal_id"]
    assert (
        edited_world.proposals[edited.proposal["proposal_id"]]["supersedes_proposal_id"]
        == original["proposal_id"]
    )

    ambiguous_world = DictWorld()
    still = _pending(ambiguous_world)
    left = _decide(ambiguous_world, "Maybe later.", "ambiguous")
    assert left.outcome == "ambiguous"
    assert ambiguous_world.proposals[still["proposal_id"]]["status"] == "pending"
    assert ambiguous_world.rows == {}


def test_supersede_approval_replaces_only_the_target_subject() -> None:
    world = DictWorld()
    meat_id = str(uuid4())
    veg_id = str(uuid4())
    world.rows[meat_id] = {
        "memory_id": meat_id,
        "location_key": "Brasaland El Poblado",
        "category": "suppliers",
        "subject_key": "meat-supplier",
        "subject_display": "meat supplier",
        "fact_text": "The meat supplier delivers on Tuesday.",
        "language": "en",
        "status": "active",
        "expires_at": None,
        "version": 1,
        "proposal_id": None,
    }
    world.rows[veg_id] = {
        "memory_id": veg_id,
        "location_key": "Brasaland El Poblado",
        "category": "suppliers",
        "subject_key": "vegetable-supplier",
        "subject_display": "vegetable supplier",
        "fact_text": "The vegetable supplier delivers on Wednesday.",
        "language": "en",
        "status": "active",
        "expires_at": None,
        "version": 1,
        "proposal_id": None,
    }
    proposal = ProposalStore(world, None).consider(
        session_id="session-1",
        origin_trace_id="trace-1",
        question="At El Poblado the vegetable supplier delivers on Thursday.",
        candidate={
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "vegetable supplier",
            "fact_text": "The vegetable supplier delivers on Thursday.",
            "rationale": "Correction.",
        },
        answer="Noted.",
    )
    # Force supersede against the vegetable row even if compare used create.
    row = world.proposals[proposal.proposal["proposal_id"]]  # type: ignore[index]
    row["operation"] = "supersede"
    row["target_memory_id"] = veg_id
    approved = _decide(world, "Yes, remember that.", "approve")
    assert approved.outcome == "approved"
    assert world.rows[veg_id]["status"] == "superseded"
    assert world.rows[meat_id]["status"] == "active"
    assert world.rows[meat_id]["fact_text"].endswith("Tuesday.")
    active = [
        row
        for row in world.rows.values()
        if row["status"] == "active" and row["subject_key"] == "vegetable-supplier"
    ]
    assert len(active) == 1
    assert active[0]["fact_text"].endswith("Thursday.")
    assert active[0]["verification_status"] == "unverified"


def test_session_ownership_and_model_ids_cannot_force_a_decision() -> None:
    world = DictWorld()
    pending = _pending(world, session_id="session-owner")
    foreign = _decide(
        world,
        "Yes, remember that.",
        "approve",
        session_id="session-other",
        claimed_proposal_id=pending["proposal_id"],
    )
    assert foreign.outcome == "ignored"
    assert world.proposals[pending["proposal_id"]]["status"] == "pending"
    assert world.rows == {}
    with pytest.raises(InvalidMemory):
        DecisionStore(world).decide(
            session_id="bad session",
            origin_trace_id="trace-1",
            question="Yes, remember that.",
            answer="Ok.",
            action="approve",
        )
    claimed = _decide(
        world,
        "Yes, remember that.",
        "approve",
        session_id="session-owner",
        claimed_proposal_id="11111111-1111-1111-1111-111111111111",
    )
    assert claimed.outcome == "ignored"
    assert world.proposals[pending["proposal_id"]]["status"] == "pending"


def test_expired_proposal_cannot_be_approved() -> None:
    world = DictWorld()
    pending = _pending(world)
    pending["pending_until"] = _NOW - timedelta(days=1)
    refused = DecisionStore(world).decide(
        session_id="session-1",
        origin_trace_id="trace-expired",
        question="Yes, remember that.",
        answer="Ok.",
        action="approve",
    )
    assert refused.outcome in {"ignored", "expired"}
    assert world.rows == {}
    assert world.proposals[pending["proposal_id"]]["status"] == "discarded"


def test_failed_decision_write_leaves_no_partial_state() -> None:
    world = DictWorld()
    pending = _pending(world)
    world.fail_stage = "audit"
    with pytest.raises(MemoryUnavailable):
        _decide(world, "Yes, remember that.", "approve")
    world.fail_stage = None
    assert world.proposals[pending["proposal_id"]]["status"] == "pending"
    assert world.rows == {}
    assert all(row["event_type"] != "approved" for row in world.audits)


def test_graph_approval_and_rejection_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    world = DictWorld()
    store = ProposalStore(world, None)
    decisions = DecisionStore(world)
    pending = store.consider(
        session_id="session-graph",
        origin_trace_id="trace-setup",
        question="At El Poblado the vegetable supplier delivers on Wednesday.",
        candidate={
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "vegetable supplier",
            "fact_text": "The vegetable supplier delivers on Wednesday.",
            "rationale": "Correction.",
        },
        answer="Noted.",
    )
    assert pending.saved

    def retrieve(question: str, **_kwargs: object) -> list[dict]:
        del question
        return [{"text": "Close the grill.", "source_document": "playbook", "section": "Close"}]

    def generate_answer(question: str, context: list[dict], **kwargs: object) -> str:
        del context, kwargs
        if "don't remember" in question.casefold() or "don't remember" in question:
            action = "reject"
            answer = "Understood."
        elif question.strip().casefold() in {"yes", "sí", "si"}:
            action = "approve"
            answer = "Okay."
        else:
            action = "approve"
            answer = "Saved."
        return json.dumps({"answer": answer, "memory_action": action, "proposal": None})

    monkeypatch.setattr(rag, "retrieve", retrieve)
    monkeypatch.setattr(rag, "generate_answer", generate_answer)
    monkeypatch.setattr("services.agent.nodes.proposal_store", lambda: store)
    monkeypatch.setattr("services.agent.nodes.decision_store", lambda: decisions)

    bare = agent_graph.invoke(
        {"question": "yes", "session_id": "session-graph"},
        invoke_config("trace-bare"),
    )
    assert bare.get("memory_proposal") is not None
    assert world.rows == {}

    approved = agent_graph.invoke(
        {"question": "Yes, remember that.", "session_id": "session-graph"},
        invoke_config("trace-approve"),
    )
    assert "saved" in approved["answer"].casefold() or "I saved" in approved["answer"]
    assert approved.get("memory_proposal") is None
    assert len(world.rows) == 1
    assert next(iter(world.rows.values()))["verification_status"] == "unverified"

    world2 = DictWorld()
    store2 = ProposalStore(world2, None)
    decisions2 = DecisionStore(world2)
    store2.consider(
        session_id="session-reject",
        origin_trace_id="trace-setup-2",
        question="At El Poblado the vegetable supplier delivers on Wednesday.",
        candidate={
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "vegetable supplier",
            "fact_text": "The vegetable supplier delivers on Wednesday.",
            "rationale": "Correction.",
        },
        answer="Noted.",
    )
    monkeypatch.setattr("services.agent.nodes.proposal_store", lambda: store2)
    monkeypatch.setattr("services.agent.nodes.decision_store", lambda: decisions2)
    rejected = agent_graph.invoke(
        {"question": "No, don't remember that.", "session_id": "session-reject"},
        invoke_config("trace-reject"),
    )
    assert "will not save" in rejected["answer"].casefold()
    assert world2.rows == {}
    assert all(row["status"] != "pending" for row in world2.proposals.values())


def test_response_compatibility_still_omits_null_proposal() -> None:
    from app.routers.agent import AgentQueryResponse

    plain = AgentQueryResponse(answer="Noted.", trace_id="trace-1")
    assert plain.model_dump(exclude_none=True) == {"answer": "Noted.", "trace_id": "trace-1"}


def test_create_path_never_trusts_model_verification_status() -> None:
    world = DictWorld()
    _pending(world, verification_ref="BRS-000111")
    approved = _decide(world, "Yes, remember that.", "approve")
    assert approved.outcome == "approved"
    memory = next(iter(world.rows.values()))
    assert memory["verification_status"] == "unverified"
    assert memory["verification_ref"] == "BRS-000111"
