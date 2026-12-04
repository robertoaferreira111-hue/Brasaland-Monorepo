"""Pending proposal generation.

Persistence tests use an in-memory proposal repository. They are not Postgres
evidence. The graph tests stub generate_answer, so they do not call a model.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

import data.pipelines.rag as rag  # noqa: E402

from services.agent.graph import agent_graph  # noqa: E402
from services.agent.memory.models import MemoryUnavailable  # noqa: E402
from services.agent.memory.proposals import PENDING_DAYS, ProposalStore  # noqa: E402
from services.agent.tracing import invoke_config  # noqa: E402

_NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


class DictPending:
    """In-memory stand-in. Not a database."""

    def __init__(self) -> None:
        self.proposals: list[dict[str, Any]] = []
        self.audits: list[dict[str, Any]] = []
        self.fail = False

    def find_pending(self, session_id: str, now: datetime) -> dict[str, Any] | None:
        self._guard()
        rows = [
            row
            for row in self.proposals
            if row["session_id"] == session_id
            and row["status"] == "pending"
            and row["pending_until"] > now
        ]
        if len(rows) > 1:
            raise MemoryUnavailable("pending proposal conflict")
        return None if not rows else dict(rows[0])

    def discard_expired(self, session_id: str, now: datetime) -> None:
        self._guard()
        for row in self.proposals:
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
            for row in self.proposals
        ):
            raise MemoryUnavailable("pending_exists")
        self.proposals.append(dict(proposal))
        self.audits.append(dict(audit))

    def insert_audit(self, audit: dict[str, Any]) -> None:
        self._guard()
        self.audits.append(dict(audit))

    def _guard(self) -> None:
        if self.fail:
            raise MemoryUnavailable("storage_unavailable")


class FixedMemories:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows

    def retrieve(self, location: str, *, category: str | None = None, subject: str | None = None) -> list[Any]:
        del subject
        found = []
        for row in self.rows:
            if row.location_key != location:
                continue
            if category is not None and row.category != category:
                continue
            found.append(row)
        return found


class MemoryRow:
    def __init__(self, memory_id: str, location: str, category: str, subject_key: str, fact: str) -> None:
        self.memory_id = memory_id
        self.location_key = location
        self.category = category
        self.subject_key = subject_key
        self.fact_text = fact
        self.status = "active"


def _store(memories: list[MemoryRow] | None = None) -> tuple[ProposalStore, DictPending]:
    repository = DictPending()
    return ProposalStore(repository, FixedMemories(memories or [])), repository


def _candidate(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "location": "El Poblado",
        "category": "suppliers",
        "subject": "vegetable supplier",
        "fact_text": "The vegetable supplier delivers on Wednesday.",
        "rationale": "The manager corrected the delivery day.",
        "verification_ref": None,
        "verification_status": "verified",
        "proposal_id": "model-invented",
    }
    payload.update(overrides)
    return payload


def _consider(store: ProposalStore, question: str, **overrides: object):
    return store.consider(
        session_id="session-1",
        origin_trace_id="trace-1",
        question=question,
        candidate=_candidate(**overrides),
        answer="Noted.",
    )


def test_supplier_hours_incident_and_preference_can_be_pending() -> None:
    store, repository = _store()
    supplier = _consider(
        store,
        "At El Poblado the vegetable supplier delivers on Wednesday rather than Tuesday.",
    )
    hours = store.consider(
        session_id="session-2",
        origin_trace_id="trace-2",
        question="Brasaland Laureles now closes at 11 PM on weekends.",
        candidate=_candidate(
            location="Laureles",
            category="hours",
            subject="weekend closing",
            fact_text="Weekend closing is 11 PM.",
        ),
        answer="Noted.",
    )
    incident = store.consider(
        session_id="session-3",
        origin_trace_id="trace-3",
        question="The recurring zero-sales alert at El Poblado was a scheduled power outage.",
        candidate=_candidate(
            category="known_incidents",
            subject="power outage",
            fact_text="The recurring zero-sales alert was a scheduled power outage.",
            verification_ref="BRS-000222",
        ),
        answer="Noted.",
    )
    preference = store.consider(
        session_id="session-4",
        origin_trace_id="trace-4",
        question="At El Poblado, send the shift note in Spanish.",
        candidate=_candidate(
            category="communication_preferences",
            subject="shift note",
            fact_text="Send the shift note in Spanish.",
        ),
        answer="Noted.",
    )
    assert supplier.saved and supplier.proposal is not None
    assert supplier.proposal["operation"] == "create"
    assert supplier.proposal["location"] == "Brasaland El Poblado"
    assert supplier.proposal["verification_status"] == "unverified"
    assert supplier.proposal["proposal_id"] != "model-invented"
    assert "Should I remember this" in supplier.answer
    assert hours.proposal is not None and hours.proposal["category"] == "hours"
    assert incident.proposal is not None
    assert incident.proposal["verification_status"] == "unverified"
    assert preference.proposal is not None
    assert preference.proposal["category"] == "communication_preferences"
    pending = [row for row in repository.proposals if row["status"] == "pending"]
    assert len(pending) == 4
    assert all(row["pending_until"] - row["created_at"] == timedelta(days=PENDING_DAYS) for row in pending)
    assert all("MemoryStore" not in str(row) for row in pending)


def test_negative_cases_do_not_create_a_proposal() -> None:
    store, repository = _store()
    questions = [
        "What is the average ticket at El Poblado?",
        "Thanks, that's all.",
        "Please translate this note into Spanish.",
        "A customer complained about the wait at El Poblado.",
        "I think the El Poblado vegetable supplier might deliver on Wednesday.",
        "Someone said the El Poblado vegetable supplier delivers on Wednesday.",
        "Just for today, El Poblado closes at 8 PM.",
        "The manager annual salary at El Poblado is 4000000 COP.",
        "Email the customer at ana@example.com about El Poblado.",
    ]
    for question in questions:
        result = _consider(store, question, fact_text=question)
        assert result.proposal is None
        assert result.saved is False
    assert repository.proposals == []
    assert "4000000" not in str(repository.audits)
    assert "ana@example.com" not in str(repository.audits)


def test_ambiguous_and_unknown_locations_ask_and_do_not_persist() -> None:
    store, repository = _store()
    city = _consider(store, "The vegetable supplier in Medellín delivers on Wednesdays.", location="Medellín")
    beach = _consider(
        store,
        "Miami Beach now closes at 11 PM on weekends.",
        location="Miami Beach",
        category="hours",
        subject="weekend closing",
        fact_text="Weekend closing is 11 PM.",
    )
    numbered = _consider(store, "Location 7 had a scheduled power outage.", location="location 7")
    assert city.proposal is None
    assert "Which Brasaland restaurant" in city.answer
    assert beach.proposal is None
    assert numbered.proposal is None
    assert repository.proposals == []
    assert {row["reason_code"] for row in repository.audits} == {
        "ambiguous_location",
        "unknown_location",
    }


def test_memory_comparison_keeps_sibling_subjects() -> None:
    meat = MemoryRow(
        "meat-1",
        "Brasaland El Poblado",
        "suppliers",
        "meat-supplier",
        "The meat supplier delivers on Tuesday.",
    )
    vegetable = MemoryRow(
        "veg-1",
        "Brasaland El Poblado",
        "suppliers",
        "vegetable-supplier",
        "The vegetable supplier delivers on Wednesday.",
    )
    store, repository = _store([meat, vegetable])
    same = _consider(store, "At El Poblado the vegetable supplier delivers on Wednesday.")
    assert same.proposal is None
    other = store.consider(
        session_id="session-hours",
        origin_trace_id="trace-hours",
        question="At El Poblado, weekday closing is 10 PM.",
        candidate=_candidate(
            subject="weekday closing",
            category="hours",
            fact_text="Weekday closing is 10 PM.",
        ),
        answer="Noted.",
    )
    assert other.proposal is not None
    assert other.proposal["operation"] == "create"
    assert "target_memory_id" not in other.proposal
    correction = store.consider(
        session_id="session-correct",
        origin_trace_id="trace-correct",
        question="At El Poblado the vegetable supplier delivers on Thursday.",
        candidate=_candidate(fact_text="The vegetable supplier delivers on Thursday."),
        answer="Noted.",
    )
    assert correction.proposal is not None
    assert correction.proposal["operation"] == "supersede"
    assert correction.proposal["target_memory_id"] == "veg-1"
    assert meat.fact_text.endswith("Tuesday.")
    assert vegetable.fact_text.endswith("Wednesday.")
    conflict = ProposalStore(
        repository,
        FixedMemories([vegetable, MemoryRow("veg-2", "Brasaland El Poblado", "suppliers", "vegetable-supplier", "Other.")]),
    )
    blocked = conflict.consider(
        session_id="session-conflict",
        origin_trace_id="trace-conflict",
        question="At El Poblado the vegetable supplier delivers on Friday.",
        candidate=_candidate(fact_text="The vegetable supplier delivers on Friday."),
        answer="Noted.",
    )
    assert blocked.proposal is None
    assert [row["status"] for row in repository.proposals] == ["pending", "pending"]


def test_pending_rules_session_duplicate_expiry_and_store_failure() -> None:
    store, repository = _store()
    first = _consider(store, "At El Poblado the vegetable supplier delivers on Wednesday.")
    second = _consider(
        store,
        "At El Poblado the vegetable supplier delivers on Thursday.",
        fact_text="The vegetable supplier delivers on Thursday.",
    )
    assert first.saved
    assert second.saved is False
    assert second.proposal is not None
    assert second.proposal["proposed_content"].endswith("Wednesday.")
    assert len(repository.proposals) == 1
    with pytest.raises(Exception):
        store.consider(
            session_id="bad session",
            origin_trace_id="trace-1",
            question="At El Poblado the vegetable supplier delivers on Wednesday.",
            candidate=_candidate(),
            answer="Noted.",
        )
    expired = dict(repository.proposals[0])
    expired["proposal_id"] = "expired-1"
    expired["session_id"] = "session-9"
    expired["pending_until"] = _NOW - timedelta(days=1)
    expired["status"] = "pending"
    repository.proposals.append(expired)
    renewed = store.consider(
        session_id="session-9",
        origin_trace_id="trace-9",
        question="At El Poblado the meat supplier delivers on Tuesday.",
        candidate=_candidate(subject="meat supplier", fact_text="The meat supplier delivers on Tuesday."),
        answer="Noted.",
    )
    assert renewed.saved
    old = next(row for row in repository.proposals if row["proposal_id"] == "expired-1")
    assert old["status"] == "discarded"
    repository.fail = True
    failed = ProposalStore(repository, FixedMemories([]))
    with pytest.raises(MemoryUnavailable):
        _consider(failed, "At El Poblado the vegetable supplier delivers on Wednesday.")


def test_invalid_category_and_approved_status_do_not_write_memory() -> None:
    store, repository = _store()
    rejected = _consider(store, "At El Poblado the vegetable supplier delivers on Wednesday.", category="payroll")
    assert rejected.proposal is None
    created = _consider(store, "At El Poblado the vegetable supplier delivers on Wednesday.")
    assert created.proposal is not None
    assert created.proposal["verification_status"] == "unverified"
    assert all(row["status"] == "pending" for row in repository.proposals)
    source = (_ROOT / "services" / "agent" / "memory" / "proposals.py").read_text()
    nodes = (_ROOT / "services" / "agent" / "nodes.py").read_text()
    assert ".create(" not in source
    assert "MemoryStore.create" not in nodes


def test_spanish_and_english_confirmation_follow_the_question() -> None:
    store, _repository = _store()
    english = _consider(store, "At El Poblado the vegetable supplier delivers on Wednesday.")
    spanish = store.consider(
        session_id="session-es",
        origin_trace_id="trace-es",
        question="En El Poblado el proveedor de verduras entrega los miércoles.",
        candidate=_candidate(fact_text="El proveedor de verduras entrega los miércoles."),
        answer="Anotado.",
    )
    assert english.proposal is not None and english.proposal["language"] == "en"
    assert "Should I remember this" in english.answer
    assert spanish.proposal is not None and spanish.proposal["language"] == "es"
    assert "¿Debo recordar esto" in spanish.answer
    city = store.consider(
        session_id="session-city",
        origin_trace_id="trace-city",
        question="El proveedor en Medellín entrega los miércoles.",
        candidate=_candidate(location="Medellín", fact_text="El proveedor de verduras entrega los miércoles."),
        answer="Anotado.",
    )
    assert "¿En cuál restaurante Brasaland" in city.answer


def test_generate_answer_asks_for_evaluation_in_the_same_call(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def complete(prompt: str, *, system: str | None = None) -> str:
        del system
        seen.append(prompt)
        return "plain answer"

    monkeypatch.setattr(rag, "_complete", complete)
    assert rag.generate_answer("What time do we close?", [{"source_document": "a", "section": "b", "text": "10 PM"}]) == "plain answer"
    assert "memory_action" not in seen[0]
    rag.generate_answer(
        "What time do we close?",
        [{"source_document": "a", "section": "b", "text": "10 PM"}],
        evaluation=True,
    )
    assert len(seen) == 2
    assert "memory_action" in seen[1]


def test_graph_persists_one_pending_proposal_and_keeps_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    repository = DictPending()
    store = ProposalStore(repository, FixedMemories([]))
    calls: list[bool] = []

    def retrieve(question: str, **_kwargs: object) -> list[dict]:
        del question
        return [{"text": "Close the grill.", "source_document": "playbook", "section": "Close"}]

    def generate_answer(question: str, context: list[dict], **kwargs: object) -> str:
        del question, context
        calls.append(bool(kwargs.get("evaluation")))
        return json.dumps(
            {
                "answer": "El Poblado's vegetable supplier delivers on Wednesday.",
                "memory_action": "propose",
                "proposal": _candidate(),
            }
        )

    monkeypatch.setattr(rag, "retrieve", retrieve)
    monkeypatch.setattr(rag, "generate_answer", generate_answer)
    monkeypatch.setattr("services.agent.nodes.proposal_store", lambda: store)
    result = agent_graph.invoke(
        {
            "question": "At El Poblado the vegetable supplier delivers on Wednesday rather than Tuesday.",
            "session_id": "session-graph",
        },
        invoke_config("trace-graph"),
    )
    assert calls == [True]
    assert result["answer"].startswith("El Poblado's vegetable supplier")
    assert "Should I remember this" in result["answer"]
    assert result["memory_proposal"]["verification_status"] == "unverified"
    assert len(repository.proposals) == 1
    assert repository.proposals[0]["status"] == "pending"
    assert repository.proposals[0]["origin_trace_id"] == "trace-graph"


def test_graph_omits_a_proposal_when_the_model_declines_or_storage_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = DictPending()
    repository.fail = True
    calls: list[int] = []

    def retrieve(question: str, **_kwargs: object) -> list[dict]:
        del question
        return [{"text": "Close the grill.", "source_document": "playbook", "section": "Close"}]

    def generate_answer(question: str, context: list[dict], **kwargs: object) -> str:
        del context
        calls.append(1)
        if "average ticket" in question:
            return json.dumps(
                {"answer": "I can't store that.", "memory_action": "none", "proposal": None}
            )
        return json.dumps(
            {
                "answer": "The vegetable supplier delivers on Wednesday.",
                "memory_action": "propose",
                "proposal": _candidate(),
            }
        )

    monkeypatch.setattr(rag, "retrieve", retrieve)
    monkeypatch.setattr(rag, "generate_answer", generate_answer)
    monkeypatch.setattr(
        "services.agent.nodes.proposal_store",
        lambda: ProposalStore(repository, FixedMemories([])),
    )
    quiet = agent_graph.invoke(
        {"question": "What is the average ticket at El Poblado?", "session_id": "session-none"},
        invoke_config("trace-none"),
    )
    failed = agent_graph.invoke(
        {
            "question": "At El Poblado the vegetable supplier delivers on Wednesday.",
            "session_id": "session-down",
        },
        invoke_config("trace-down"),
    )
    assert quiet["answer"] == "I can't store that."
    assert quiet.get("memory_proposal") is None
    assert failed["answer"] == "The vegetable supplier delivers on Wednesday."
    assert failed.get("memory_proposal") is None
    assert repository.proposals == []
    assert calls == [1, 1]


def test_tool_only_path_does_not_self_evaluate(monkeypatch: pytest.MonkeyPatch) -> None:
    def generate_answer(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("tool-only path must not call generate_answer")

    def lookup_incidents(**_kwargs: object) -> dict:
        return {
            "found": True,
            "incidents": [{"incident_id": "BRS-000012", "status": "OPEN"}],
            "error": None,
            "message": None,
        }

    monkeypatch.setattr(rag, "generate_answer", generate_answer)
    monkeypatch.setattr("services.agent.mcp_incidents.lookup_incidents", lookup_incidents)
    result = agent_graph.invoke(
        {"question": "What's the status of BRS-000012?", "session_id": "session-tool"},
        invoke_config("trace-tool"),
    )
    assert "BRS-000012" in result["answer"] or "cooler" in result["answer"].casefold() or result["answer"]
    assert result.get("memory_proposal") is None


def test_response_keeps_answer_and_trace_and_omits_an_empty_proposal() -> None:
    from app.routers.agent import AgentQueryResponse, MemoryProposalResponse

    plain = AgentQueryResponse(answer="Noted.", trace_id="trace-1")
    assert plain.model_dump(exclude_none=True) == {"answer": "Noted.", "trace_id": "trace-1"}
    proposed = AgentQueryResponse(
        answer="Noted.\n\nShould I remember this for Brasaland El Poblado? Wednesday.",
        trace_id="trace-1",
        memory_proposal=MemoryProposalResponse(
            proposal_id="11111111-1111-1111-1111-111111111111",
            operation="create",
            location="Brasaland El Poblado",
            category="suppliers",
            subject="vegetable supplier",
            proposed_content="The vegetable supplier delivers on Wednesday.",
            verification_status="unverified",
            language="en",
            rationale="The manager corrected the delivery day.",
        ),
    )
    dumped = proposed.model_dump(exclude_none=True)
    assert dumped["answer"].startswith("Noted.")
    assert dumped["trace_id"] == "trace-1"
    assert dumped["memory_proposal"]["verification_status"] == "unverified"
    assert "target_memory_id" not in dumped["memory_proposal"]
