"""Explicit operational-memory store.

The repository double stands in for Postgres when no database is configured.
It keeps rows outside the MemoryStore instance, which is the restart check
this file can run without a server. Postgres refusal is covered separately.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from services.agent.memory.locations import (  # noqa: E402
    CANONICAL_LOCATIONS,
    AmbiguousLocation,
    UnknownLocation,
    resolve_location,
)
from services.agent.memory.models import (  # noqa: E402
    Batch,
    DuplicateActiveMemory,
    InvalidMemory,
    MemoryNotFound,
    MemoryUnavailable,
    ProhibitedMemory,
)
from services.agent.memory.verification import (  # noqa: E402
    AUTHORIZED_VERIFICATION_PROCESS,
)
from services.agent.memory.postgres import PostgresMemoryRepository  # noqa: E402
from services.agent.memory.store import MemoryStore  # noqa: E402

_MIGRATION = (
    _ROOT
    / "services"
    / "api"
    / "supabase"
    / "migrations"
    / "20261203230000_create_agent_memory.sql"
)


class DictMemoryRepository:
    """Shared rows for two store instances. commit is all or nothing."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.audits: list[dict[str, Any]] = []
        self.fail = False
        self.fail_stage: str | None = None

    def find_active(
        self, location_key: str, category: str, subject_key: str
    ) -> dict[str, Any] | None:
        self._guard()
        for row in self.rows.values():
            if _active(row) and _identity(row, location_key, category, subject_key):
                return dict(row)
        return None

    def list_active(
        self,
        location_key: str,
        category: str | None,
        subject_key: str | None,
    ) -> list[dict[str, Any]]:
        self._guard()
        found = []
        for row in self.rows.values():
            if not _active(row) or row["location_key"] != location_key:
                continue
            if category is not None and row["category"] != category:
                continue
            if subject_key is not None and row["subject_key"] != subject_key:
                continue
            found.append(dict(row))
        return sorted(found, key=lambda item: (item["category"], item["subject_key"]))

    def get(self, memory_id: str) -> dict[str, Any] | None:
        self._guard()
        row = self.rows.get(memory_id)
        return None if row is None else dict(row)

    def commit(self, batch: Batch) -> None:
        self._guard()
        snapshot = {key: dict(value) for key, value in self.rows.items()}
        for _row in batch.proposal_updates:
            raise MemoryUnavailable("proposal updates are not used by MemoryStore tests")
        for row in batch.supersede:
            current = snapshot.get(str(row["memory_id"]))
            if current is None or current["status"] != "active":
                raise MemoryUnavailable("active row was not updated")
            current["status"] = "superseded"
            current["superseded_by_memory_id"] = row["superseded_by_memory_id"]
            current["updated_at"] = row["updated_at"]
        for row in batch.expire:
            current = snapshot.get(str(row["memory_id"]))
            if current is None or current["status"] != "active":
                raise MemoryUnavailable("active row was not expired")
            current["status"] = "expired"
            current["expires_at"] = row["expires_at"]
            current["updated_at"] = row["updated_at"]
        for row in batch.verify:
            current = snapshot.get(str(row["memory_id"]))
            if (
                current is None
                or current["status"] != "active"
                or current["verification_status"] != row["expected_status"]
            ):
                raise MemoryUnavailable("verification status was not updated")
            current["verification_status"] = row["verification_status"]
            current["verification_ref"] = row["verification_ref"]
            current["verification_process"] = row["verification_process"]
            current["verification_updated_at"] = row["verification_updated_at"]
            current["updated_at"] = row["updated_at"]
        for row in batch.memories:
            for current in snapshot.values():
                if _active(current) and _identity(
                    current, row["location_key"], row["category"], row["subject_key"]
                ):
                    raise MemoryUnavailable("constraint")
            snapshot[str(row["memory_id"])] = dict(row)
        pending_audits = [*self.audits, *(dict(row) for row in batch.audits)]
        if self.fail_stage == "audit":
            raise MemoryUnavailable("audit_failed")
        self.rows = snapshot
        self.audits = pending_audits

    def _guard(self) -> None:
        if self.fail:
            raise MemoryUnavailable("storage_unavailable")


def _active(row: dict[str, Any]) -> bool:
    return row["status"] == "active" and row["expires_at"] is None


def _identity(row: dict[str, Any], location_key: str, category: str, subject_key: str) -> bool:
    return (
        row["location_key"] == location_key
        and row["category"] == category
        and row["subject_key"] == subject_key
    )


def _store() -> tuple[MemoryStore, DictMemoryRepository]:
    repository = DictMemoryRepository()
    return MemoryStore(repository), repository


def _create(store: MemoryStore, **overrides: object) -> str:
    payload: dict[str, object] = {
        "session_id": "session-1",
        "origin_trace_id": "trace-1",
        "location": "El Poblado",
        "category": "suppliers",
        "subject": "vegetable supplier",
        "fact_text": "The vegetable supplier delivers on Wednesday.",
        "language": "en",
    }
    payload.update(overrides)
    result = store.create(**payload)  # type: ignore[arg-type]
    return result.record.memory_id


def test_canonical_list_has_the_fourteen_context_restaurants() -> None:
    assert len(CANONICAL_LOCATIONS) == 14
    sql = _MIGRATION.read_text()
    for name in CANONICAL_LOCATIONS:
        assert name in sql
    lowered = sql.casefold()
    assert "insert into brasaland_knowledge" not in lowered
    assert "does not alter brasaland_knowledge" in lowered


def test_similar_location_names_do_not_collapse() -> None:
    assert resolve_location("El Poblado") == "Brasaland El Poblado"
    assert resolve_location("Envigado") == "Brasaland Envigado"
    assert resolve_location("Sabaneta") == "Brasaland Sabaneta"
    assert resolve_location("Brasaland Usaquén") == "Brasaland Usaquén"
    with pytest.raises(AmbiguousLocation):
        resolve_location("Medellín")
    with pytest.raises(AmbiguousLocation):
        resolve_location("Miami")
    with pytest.raises(UnknownLocation):
        resolve_location("Miami Beach")
    with pytest.raises(UnknownLocation):
        resolve_location("location 7")
    with pytest.raises(UnknownLocation):
        resolve_location("loc_co_01")


def test_create_and_retrieve_by_location_and_category() -> None:
    store, _repository = _store()
    created = store.create(
        session_id="session-1",
        origin_trace_id="trace-1",
        location="El Poblado",
        category="suppliers",
        subject="vegetable supplier",
        fact_text="The vegetable supplier delivers on Wednesday.",
        language="en",
        verification_ref="BRS-000111",
    )
    assert created.outcome == "created"
    assert created.record.location_key == "Brasaland El Poblado"
    assert created.record.subject_key == "vegetable-supplier"
    assert created.record.verification_status == "unverified"
    assert created.record.verification_ref == "BRS-000111"
    assert created.record.review_due_at is not None
    store.create(
        session_id="session-1",
        origin_trace_id="trace-2",
        location="Laureles",
        category="hours",
        subject="weekend closing",
        fact_text="Weekend closing is 11pm.",
        language="es",
    )
    store.create(
        session_id="session-1",
        origin_trace_id="trace-3",
        location="El Poblado",
        category="suppliers",
        subject="meat supplier",
        fact_text="The meat supplier delivers on Tuesday.",
        language="en",
    )
    pobladо = store.retrieve("Brasaland El Poblado")
    assert {row.subject_key for row in pobladо} == {
        "vegetable-supplier",
        "meat-supplier",
    }
    assert store.retrieve("Laureles")[0].location_key == "Brasaland Laureles"
    suppliers = store.retrieve("El Poblado", category="suppliers")
    assert len(suppliers) == 2
    hours = store.retrieve("El Poblado", category="hours")
    assert hours == []
    one = store.retrieve("El Poblado", subject="meat supplier")
    assert [row.fact_text for row in one] == ["The meat supplier delivers on Tuesday."]


def test_update_and_supersede_keep_only_the_new_active_fact() -> None:
    store, _repository = _store()
    memory_id = _create(store)
    updated = store.update(
        memory_id,
        session_id="session-1",
        origin_trace_id="trace-2",
        fact_text="The vegetable supplier delivers on Thursday.",
    )
    assert updated.outcome == "superseded"
    assert updated.record.version == 2
    assert updated.record.supersedes_memory_id == memory_id
    visible = store.retrieve("El Poblado", category="suppliers")
    assert [row.memory_id for row in visible] == [updated.record.memory_id]
    previous = store.get(memory_id)
    assert previous is not None
    assert previous.status == "superseded"
    meat_id = _create(
        store,
        origin_trace_id="trace-3",
        subject="meat supplier",
        fact_text="The meat supplier delivers on Tuesday.",
    )
    store.supersede(
        updated.record.memory_id,
        session_id="session-1",
        origin_trace_id="trace-4",
        fact_text="The vegetable supplier delivers on Friday.",
    )
    meat = store.get(meat_id)
    assert meat is not None
    assert meat.status == "active"
    assert meat.fact_text == "The meat supplier delivers on Tuesday."


def test_expire_removes_the_fact_from_ordinary_retrieval() -> None:
    store, _repository = _store()
    memory_id = _create(store, category="known_incidents", subject="power outage")
    created = store.get(memory_id)
    assert created is not None
    assert created.review_due_at is None
    expired = store.expire(memory_id, session_id="session-1", origin_trace_id="trace-9")
    assert expired.outcome == "expired"
    assert expired.record.status == "expired"
    assert store.retrieve("El Poblado") == []


def test_duplicate_same_text_is_a_noop_and_different_text_is_rejected() -> None:
    store, _repository = _store()
    first = _create(store)
    again = store.create(
        session_id="session-1",
        origin_trace_id="trace-2",
        location="El Poblado",
        category="suppliers",
        subject="vegetable supplier",
        fact_text="The vegetable supplier delivers on Wednesday.",
        language="en",
    )
    assert again.outcome == "duplicate_noop"
    assert again.record.memory_id == first
    with pytest.raises(DuplicateActiveMemory):
        _create(store, origin_trace_id="trace-3", fact_text="Delivers on Monday.")
    assert store.get(first) is not None
    assert store.get(first).fact_text.endswith("Wednesday.")  # type: ignore[union-attr]


def test_invalid_schema_is_rejected() -> None:
    store, _repository = _store()
    with pytest.raises(InvalidMemory):
        _create(store, session_id="bad session")
    with pytest.raises(InvalidMemory):
        _create(store, category="payroll")
    with pytest.raises(InvalidMemory):
        _create(store, language="fr")
    with pytest.raises(InvalidMemory):
        _create(store, fact_text="  ")
    assert store.retrieve("El Poblado") == []


def test_prohibited_memory_is_not_stored() -> None:
    store, repository = _store()
    with pytest.raises(ProhibitedMemory) as payroll:
        _create(store, fact_text="The manager annual salary is 4000000 COP.")
    assert payroll.value.reason == "payroll"
    with pytest.raises(ProhibitedMemory):
        _create(store, fact_text="Email the customer at ana@example.com about the delivery.")
    assert store.retrieve("El Poblado") == []
    assert {row["event_type"] for row in repository.audits} == {"refused_prohibited"}
    assert all(row["memory_id"] is None for row in repository.audits)
    assert "annual salary" not in str(repository.audits)
    assert "ana@example.com" not in str(repository.audits)


def test_unresolved_location_stores_nothing() -> None:
    store, repository = _store()
    with pytest.raises(AmbiguousLocation):
        _create(store, location="Bogotá")
    with pytest.raises(UnknownLocation):
        _create(store, location="Zaragoza")
    assert repository.rows == {}
    assert {row["reason_code"] for row in repository.audits} == {
        "ambiguous_location",
        "unknown_location",
    }


def test_rows_survive_a_new_store_instance() -> None:
    repository = DictMemoryRepository()
    first = MemoryStore(repository)
    memory_id = _create(first)
    second = MemoryStore(repository)
    loaded = second.get(memory_id)
    assert loaded is not None
    assert loaded.fact_text == "The vegetable supplier delivers on Wednesday."
    assert second.retrieve("El Poblado", category="suppliers")[0].memory_id == memory_id


def test_storage_failure_does_not_leave_a_fact() -> None:
    repository = DictMemoryRepository()
    repository.fail = True
    store = MemoryStore(repository)
    with pytest.raises(MemoryUnavailable):
        _create(store)
    repository.fail = False
    assert repository.rows == {}


def test_postgres_reports_unavailable_when_the_server_is_down() -> None:
    repository = PostgresMemoryRepository(
        "postgresql://postgres:postgres@127.0.0.1:1/brasaland"
    )
    store = MemoryStore(repository)
    with pytest.raises(MemoryUnavailable):
        _create(store)


def test_missing_memory_cannot_be_updated_or_expired() -> None:
    store, _repository = _store()
    with pytest.raises(MemoryNotFound):
        store.supersede(
            "missing",
            session_id="session-1",
            origin_trace_id="trace-1",
            fact_text="A new fact.",
        )
    with pytest.raises(MemoryNotFound):
        store.expire("missing", session_id="session-1", origin_trace_id="trace-1")


def test_agent_answer_path_does_not_call_the_memory_store() -> None:
    nodes = (_ROOT / "services" / "agent" / "nodes.py").read_text()
    graph = (_ROOT / "services" / "agent" / "graph.py").read_text()
    rag = (_ROOT / "data" / "process" / "rag.py").read_text()
    memory_source = (_ROOT / "services" / "agent" / "memory" / "store.py").read_text()
    assert "MemoryStore" not in nodes
    assert "transition_verification" not in nodes
    assert "transition_verification" not in graph
    assert "MemoryStore" not in graph
    assert "brasaland_knowledge" not in memory_source
    assert "qdrant" not in memory_source.casefold()
    assert 'COLLECTION = "brasaland_knowledge"' in rag
    assert not hasattr(MemoryStore, "retrieve_semantic")


def test_callers_cannot_mark_a_fact_verified() -> None:
    store, _repository = _store()
    with pytest.raises(InvalidMemory) as error:
        store.create(
            session_id="session-1",
            origin_trace_id="trace-1",
            location="El Poblado",
            category="known_incidents",
            subject="power outage",
            fact_text="The zero-sales alert was a power outage.",
            language="en",
            verification_status="verified",
        )
    assert error.value.reason == "verification_status"
    assert store.retrieve("El Poblado") == []


_MANUAL_FACT = (
    "Each location manager is responsible for generating the weekly supplier "
    "order every Monday before 10:00 a.m. (local time)."
)


def test_approval_stays_unverified_when_an_incident_id_is_cited() -> None:
    store, repository = _store()
    created = store.create(
        session_id="session-1",
        origin_trace_id="trace-1",
        location="El Poblado",
        category="suppliers",
        subject="weekly order",
        fact_text=_MANUAL_FACT,
        language="en",
        verification_ref="BRS-000111",
    )
    assert created.record.verification_status == "unverified"
    assert created.record.verification_ref == "BRS-000111"
    assert created.record.verification_process is None
    assert created.record.verification_updated_at is None
    with pytest.raises(InvalidMemory) as error:
        store.transition_verification(
            created.record.memory_id,
            session_id="session-1",
            origin_trace_id="trace-2",
            verification_status="source_supported",
            source_document="BRS-000111",
        )
    assert error.value.reason == "incident_id"
    assert store.get(created.record.memory_id).verification_status == "unverified"  # type: ignore[union-attr]
    assert all(row["event_type"] != "verification_transition" for row in repository.audits)


def test_source_support_requires_the_manual_to_state_the_fact() -> None:
    store, repository = _store()
    created = store.create(
        session_id="session-1",
        origin_trace_id="trace-1",
        location="El Poblado",
        category="suppliers",
        subject="weekly order",
        fact_text=_MANUAL_FACT,
        language="en",
    )
    with pytest.raises(InvalidMemory) as missing:
        store.transition_verification(
            created.record.memory_id,
            session_id="session-1",
            origin_trace_id="trace-2",
            verification_status="source_supported",
            source_document="waste-protocol",
        )
    assert missing.value.reason == "source_support"
    supported = store.transition_verification(
        created.record.memory_id,
        session_id="session-1",
        origin_trace_id="trace-3",
        verification_status="source_supported",
        source_document="supplier-ordering",
    )
    assert supported.outcome == "source_supported"
    assert supported.record.verification_status == "source_supported"
    assert supported.record.verification_ref == "manual:supplier-ordering"
    assert supported.record.verification_process is None
    assert supported.record.verification_updated_at is not None
    transition = [row for row in repository.audits if row["event_type"] == "verification_transition"]
    assert [row["reason_code"] for row in transition] == ["unverified_to_source_supported"]
    assert _MANUAL_FACT not in str(transition)


def test_verified_requires_the_named_process_and_cannot_skip_a_state() -> None:
    store, repository = _store()
    created = store.create(
        session_id="session-1",
        origin_trace_id="trace-1",
        location="Laureles",
        category="suppliers",
        subject="weekly order",
        fact_text=_MANUAL_FACT,
        language="en",
    )
    with pytest.raises(InvalidMemory) as skipped:
        store.transition_verification(
            created.record.memory_id,
            session_id="session-1",
            origin_trace_id="trace-2",
            verification_status="verified",
            verification_process=AUTHORIZED_VERIFICATION_PROCESS,
        )
    assert skipped.value.reason == "verification_transition"
    store.transition_verification(
        created.record.memory_id,
        session_id="session-1",
        origin_trace_id="trace-3",
        verification_status="source_supported",
        source_document="supplier-ordering",
    )
    with pytest.raises(InvalidMemory) as unnamed:
        store.transition_verification(
            created.record.memory_id,
            session_id="session-1",
            origin_trace_id="trace-4",
            verification_status="verified",
        )
    assert unnamed.value.reason == "verification_process"
    verified = store.transition_verification(
        created.record.memory_id,
        session_id="session-1",
        origin_trace_id="trace-5",
        verification_status="verified",
        verification_process=AUTHORIZED_VERIFICATION_PROCESS,
    )
    assert verified.record.verification_status == "verified"
    assert verified.record.verification_process == AUTHORIZED_VERIFICATION_PROCESS
    assert verified.record.verification_ref == "manual:supplier-ordering"
    assert verified.record.verification_updated_at is not None
    replaced = store.supersede(
        verified.record.memory_id,
        session_id="session-1",
        origin_trace_id="trace-6",
        fact_text="The vegetable supplier delivers on Thursday.",
    )
    assert replaced.record.verification_status == "unverified"
    assert replaced.record.verification_process is None
    previous = store.get(verified.record.memory_id)
    assert previous is not None
    assert previous.status == "superseded"
    assert previous.verification_status == "verified"
    assert _MANUAL_FACT not in str(repository.audits)


def test_duplicate_noop_does_not_write_an_audit() -> None:
    store, repository = _store()
    memory_id = _create(store)
    before = len(repository.audits)
    again = store.create(
        session_id="session-1",
        origin_trace_id="trace-2",
        location="El Poblado",
        category="suppliers",
        subject="vegetable supplier",
        fact_text="The vegetable supplier delivers on Wednesday.",
        language="en",
    )
    assert again.outcome == "duplicate_noop"
    assert again.record.memory_id == memory_id
    assert len(repository.audits) == before
    assert all(row["outcome"] != "created" or row["memory_id"] == memory_id for row in repository.audits)


def test_failed_audit_rolls_back_the_memory_change() -> None:
    store, repository = _store()
    memory_id = _create(store)
    before = len(repository.audits)
    repository.fail_stage = "audit"
    with pytest.raises(MemoryUnavailable):
        store.supersede(
            memory_id,
            session_id="session-1",
            origin_trace_id="trace-2",
            fact_text="The vegetable supplier delivers on Thursday.",
        )
    repository.fail_stage = None
    current = store.get(memory_id)
    assert current is not None
    assert current.status == "active"
    assert current.fact_text.endswith("Wednesday.")
    assert len(repository.rows) == 1
    assert len(repository.audits) == before


def test_conflicting_active_subject_does_not_keep_a_second_row() -> None:
    store, repository = _store()
    _create(store)
    existing = next(iter(repository.rows.values()))
    conflict = dict(existing)
    conflict["memory_id"] = "11111111-1111-1111-1111-111111111111"
    batch = Batch()
    batch.memories.append(conflict)
    batch.audits.append(dict(repository.audits[0]))
    before = len(repository.audits)
    with pytest.raises(MemoryUnavailable):
        repository.commit(batch)
    assert list(repository.rows) == [existing["memory_id"]]
    assert len(repository.audits) == before


def test_repository_rolls_back_when_the_audit_statement_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control-flow check only. This does not open Postgres."""
    store, source = _store()
    _create(store)
    batch = Batch()
    batch.memories.append(dict(next(iter(source.rows.values()))))
    batch.audits.append(dict(source.audits[0]))
    connection = _RollbackConnection()
    repository = PostgresMemoryRepository("postgresql://example/unused")
    monkeypatch.setattr(repository, "_connect", lambda: connection)
    with pytest.raises(MemoryUnavailable):
        repository.commit(batch)
    assert connection.rolled_back
    assert connection.committed is False


class _RollbackConnection:
    def __init__(self) -> None:
        self.rolled_back = False
        self.committed = False

    def cursor(self) -> "_RollbackCursor":
        return _RollbackCursor()

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        return None


class _RollbackCursor:
    def __enter__(self) -> "_RollbackCursor":
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def execute(self, statement: str, _params: object = None) -> None:
        self.rowcount = 1
        if "audit_events" in statement:
            raise RuntimeError("audit failed")
