"""Postgres evidence for operational memory.

These tests migrate an isolated database named by
`AGENT_MEMORY_TEST_DATABASE_URL`. They do not read `DATABASE_URL` and they
refuse shared databases. A skip is not database evidence.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier, Thread
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from services.agent.memory.decisions import DecisionStore  # noqa: E402
from services.agent.memory.models import (  # noqa: E402
    DuplicateActiveMemory,
    MemoryUnavailable,
)
from services.agent.memory.postgres import PostgresMemoryRepository  # noqa: E402
from services.agent.memory.proposals import ProposalStore  # noqa: E402
from services.agent.memory.store import MemoryStore  # noqa: E402
from services.agent.memory.verification import (  # noqa: E402
    AUTHORIZED_VERIFICATION_PROCESS,
)

_MIGRATION = (
    _ROOT
    / "services"
    / "api"
    / "supabase"
    / "migrations"
    / "20261203230000_create_agent_memory.sql"
)
_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_REQUIRED_TABLES = (
    "proposals",
    "decisions",
    "memories",
    "audit_events",
    "consolidations",
)
_MANUAL_FACT = (
    "Each location manager is responsible for generating the weekly supplier "
    "order every Monday before 10:00 a.m. (local time)."
)


class _EmptyMemories:
    def retrieve(
        self, location: str, *, category: str | None = None, subject: str | None = None
    ) -> list[object]:
        del location, category, subject
        return []


def _database_url() -> str:
    url = os.environ.get("AGENT_MEMORY_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip(
            "AGENT_MEMORY_TEST_DATABASE_URL is not set. "
            "In-memory tests are not Postgres evidence."
        )
    parts = urlsplit(url)
    name = parts.path.lstrip("/").split("?")[0]
    if name in _SHARED:
        pytest.fail(f"refusing to migrate shared database {name or '(empty)'}")
    if "test" not in name.casefold():
        pytest.fail(f"refusing database without a test marker: {name}")
    return url


def _counts(url: str) -> dict[str, int]:
    connection = psycopg.connect(url)
    try:
        with connection.cursor() as cursor:
            counts: dict[str, int] = {}
            for table in _REQUIRED_TABLES:
                cursor.execute(f"select count(*) from agent_memory.{table}")
                counts[table] = int(cursor.fetchone()[0])
            return counts
    finally:
        connection.close()


@pytest.fixture
def database_url() -> str:
    url = _database_url()
    try:
        connection = psycopg.connect(url, connect_timeout=3)
    except Exception as exc:
        pytest.skip(f"isolated Postgres is unavailable: {exc}")
    try:
        _apply(connection)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                truncate table
                    agent_memory.consolidations,
                    agent_memory.audit_events,
                    agent_memory.memories,
                    agent_memory.decisions,
                    agent_memory.proposals
                """
            )
        connection.commit()
    finally:
        connection.close()
    return url


def _apply(connection: Any) -> None:
    script = _MIGRATION.read_text()
    with connection.cursor() as cursor:
        # Rebuild so CREATE IF NOT EXISTS cannot keep a stale constraint set.
        cursor.execute("drop schema if exists agent_memory cascade")
        for statement in script.split(";"):
            if statement.strip():
                cursor.execute(statement)
    connection.commit()


def _store(url: str) -> MemoryStore:
    return MemoryStore(PostgresMemoryRepository(url))


def _proposals(url: str) -> ProposalStore:
    return ProposalStore(PostgresMemoryRepository(url), _EmptyMemories())


def _decisions(url: str) -> DecisionStore:
    return DecisionStore(PostgresMemoryRepository(url))


def _create(store: MemoryStore, **overrides: object) -> str:
    payload: dict[str, object] = {
        "session_id": "session-1",
        "origin_trace_id": uuid4().hex,
        "location": "El Poblado",
        "category": "suppliers",
        "subject": "vegetable supplier",
        "fact_text": "The vegetable supplier delivers on Wednesday.",
        "language": "en",
    }
    payload.update(overrides)
    return store.create(**payload).record.memory_id  # type: ignore[arg-type]


def _pending(url: str, **overrides: object):
    payload: dict[str, object] = {
        "session_id": "session-pending",
        "origin_trace_id": uuid4().hex,
        "question": "At El Poblado the vegetable supplier delivers on Wednesday.",
        "candidate": {
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "vegetable supplier",
            "fact_text": "The vegetable supplier delivers on Wednesday.",
            "rationale": "The manager corrected the delivery day.",
            "verification_ref": "BRS-000111",
        },
        "answer": "Noted.",
    }
    payload.update(overrides)
    return _proposals(url).consider(**payload)  # type: ignore[arg-type]


def test_migration_creates_schema_indexes_and_refuses_shared_names(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = urlsplit(database_url)
    name = parts.path.lstrip("/").split("?")[0]
    assert name == "brasaland_agent_memory_test"
    assert "test" in name
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                select table_name
                from information_schema.tables
                where table_schema = 'agent_memory'
                order by table_name
                """
            )
            tables = [row[0] for row in cursor.fetchall()]
            cursor.execute(
                """
                select indexname
                from pg_indexes
                where schemaname = 'agent_memory'
                order by indexname
                """
            )
            indexes = {row[0] for row in cursor.fetchall()}
            cursor.execute(
                """
                select conname
                from pg_constraint
                where conrelid = 'agent_memory.memories'::regclass
                """
            )
            constraints = {row[0] for row in cursor.fetchall()}
            cursor.execute(
                """
                select nspname from pg_namespace
                where nspname in ('brasaland_knowledge', 'qdrant')
                """
            )
            foreign = cursor.fetchall()
    finally:
        connection.close()
    assert tables == sorted(_REQUIRED_TABLES)
    assert "memories_one_active_subject" in indexes
    assert "proposals_one_pending_session" in indexes
    assert "memories_location_check" in constraints
    assert "memories_verification_state_check" in constraints
    assert foreign == []
    monkeypatch.setenv(
        "AGENT_MEMORY_TEST_DATABASE_URL",
        "postgresql://memory_test:memory_test@127.0.0.1:55432/brasaland",
    )
    with pytest.raises(pytest.fail.Exception, match="refusing to migrate shared database"):
        _database_url()


def test_migration_insert_and_a_second_connection_can_read(database_url: str) -> None:
    first = _store(database_url)
    memory_id = _create(first)
    second = _store(database_url)
    loaded = second.get(memory_id)
    assert loaded is not None
    assert loaded.fact_text.endswith("Wednesday.")
    assert loaded.verification_status == "unverified"
    meat = _create(
        second,
        subject="meat supplier",
        fact_text="The meat supplier delivers on Tuesday.",
    )
    visible = first.retrieve("El Poblado", category="suppliers")
    assert {row.memory_id for row in visible} == {memory_id, meat}
    assert first.retrieve("Laureles") == []


def test_location_isolation_and_expiration(database_url: str) -> None:
    store = _store(database_url)
    home = _create(store, location="El Poblado")
    other = _create(
        store,
        location="Laureles",
        subject="weekend closing",
        category="hours",
        fact_text="Weekend closing is 11pm.",
        language="es",
    )
    assert [row.memory_id for row in store.retrieve("El Poblado")] == [home]
    expired = store.expire(home, session_id="session-1", origin_trace_id="trace-expire")
    assert expired.record.status == "expired"
    fresh = _store(database_url)
    assert fresh.retrieve("El Poblado") == []
    kept = fresh.get(other)
    assert kept is not None and kept.status == "active"


def test_supersede_replaces_one_subject(database_url: str) -> None:
    store = _store(database_url)
    original = _create(store)
    meat = _create(
        store,
        subject="meat supplier",
        fact_text="The meat supplier delivers on Tuesday.",
    )
    updated = store.supersede(
        original,
        session_id="session-1",
        origin_trace_id="trace-supersede",
        fact_text="The vegetable supplier delivers on Thursday.",
    )
    visible = _store(database_url).retrieve("El Poblado", category="suppliers")
    assert {row.memory_id for row in visible} == {updated.record.memory_id, meat}
    previous = store.get(original)
    assert previous is not None and previous.status == "superseded"
    assert updated.record.verification_status == "unverified"


def test_unique_active_subject_and_concurrent_create(database_url: str) -> None:
    store = _store(database_url)
    barrier = Barrier(2)
    winner: list[str] = []
    errors: list[BaseException] = []

    def attempt(trace: str) -> None:
        local = _store(database_url)
        barrier.wait(timeout=5)
        try:
            winner.append(
                _create(local, origin_trace_id=trace, session_id=f"s-{trace}")
            )
        except (DuplicateActiveMemory, MemoryUnavailable) as exc:
            errors.append(exc)

    threads = [Thread(target=attempt, args=(f"trace-{index}",)) for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    rows = store.retrieve("El Poblado", subject="vegetable supplier")
    assert len(rows) == 1
    assert len(winner) == 1
    assert len(errors) == 1


def test_audit_failure_rolls_back_the_postgres_transaction(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.agent.memory import postgres as postgres_module

    real_insert = postgres_module._insert

    def fail_audit(cursor: Any, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
        real_insert(cursor, table, columns, rows)
        if table == "audit_events":
            raise RuntimeError("audit failed")

    monkeypatch.setattr(postgres_module, "_insert", fail_audit)
    store = _store(database_url)
    with pytest.raises(MemoryUnavailable):
        _create(store)
    assert _store(database_url).retrieve("El Poblado") == []
    assert _counts(database_url)["memories"] == 0
    assert _counts(database_url)["audit_events"] == 0
    assert _counts(database_url)["proposals"] == 0
    monkeypatch.setattr(postgres_module, "_insert", real_insert)
    recovered = _create(_store(database_url), origin_trace_id="trace-recover")
    assert _store(database_url).get(recovered) is not None


def test_memory_insert_failure_rolls_back_proposal_and_decision(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.agent.memory import postgres as postgres_module

    real_insert = postgres_module._insert

    def fail_memory(cursor: Any, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
        if table == "memories":
            raise RuntimeError("memory failed")
        real_insert(cursor, table, columns, rows)

    monkeypatch.setattr(postgres_module, "_insert", fail_memory)
    with pytest.raises(MemoryUnavailable):
        _create(_store(database_url))
    counts = _counts(database_url)
    assert counts["memories"] == 0
    assert counts["proposals"] == 0
    assert counts["decisions"] == 0
    assert counts["audit_events"] == 0


def test_supersede_failure_leaves_the_previous_row_active(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.agent.memory import postgres as postgres_module

    store = _store(database_url)
    original = _create(store)
    real_insert = postgres_module._insert

    def fail_replacement(
        cursor: Any, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]
    ) -> None:
        if table == "memories":
            raise RuntimeError("replacement failed")
        real_insert(cursor, table, columns, rows)

    monkeypatch.setattr(postgres_module, "_insert", fail_replacement)
    with pytest.raises(MemoryUnavailable):
        store.supersede(
            original,
            session_id="session-1",
            origin_trace_id="trace-fail-supersede",
            fact_text="The vegetable supplier delivers on Thursday.",
        )
    current = _store(database_url).get(original)
    assert current is not None
    assert current.status == "active"
    assert current.fact_text.endswith("Wednesday.")
    assert len(_store(database_url).retrieve("El Poblado", subject="vegetable supplier")) == 1


def test_verification_constraint_and_server_transition(database_url: str) -> None:
    store = _store(database_url)
    memory_id = _create(
        store,
        subject="weekly order",
        fact_text=_MANUAL_FACT,
        verification_ref="BRS-000111",
    )
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            with pytest.raises(psycopg.errors.CheckViolation):
                cursor.execute(
                    """
                    update agent_memory.memories
                    set verification_status = 'verified',
                        verification_process = null
                    where memory_id = %(memory_id)s
                    """,
                    {"memory_id": memory_id},
                )
        connection.rollback()
    finally:
        connection.close()
    supported = store.transition_verification(
        memory_id,
        session_id="session-1",
        origin_trace_id="trace-source",
        verification_status="source_supported",
        source_document="supplier-ordering",
    )
    assert supported.record.verification_status == "source_supported"
    verified = store.transition_verification(
        memory_id,
        session_id="session-1",
        origin_trace_id="trace-verified",
        verification_status="verified",
        verification_process=AUTHORIZED_VERIFICATION_PROCESS,
    )
    reloaded = _store(database_url).get(memory_id)
    assert reloaded is not None
    assert reloaded.verification_status == "verified"
    assert reloaded.verification_process == AUTHORIZED_VERIFICATION_PROCESS
    assert verified.record.verification_updated_at is not None


def test_pending_proposal_lifecycle_across_repository_instances(database_url: str) -> None:
    first = _pending(database_url)
    assert first.saved and first.proposal is not None
    second = _pending(
        database_url,
        origin_trace_id="trace-pending-2",
        candidate={
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "meat supplier",
            "fact_text": "The meat supplier delivers on Tuesday.",
            "rationale": "A second subject.",
        },
    )
    assert second.saved is False
    assert second.proposal is not None
    assert second.proposal["proposal_id"] == first.proposal["proposal_id"]
    other = _pending(
        database_url,
        session_id="session-other",
        origin_trace_id="trace-other",
    )
    assert other.saved
    foreign = _decisions(database_url).decide(
        session_id="session-other",
        origin_trace_id="trace-foreign",
        question="Yes, remember that.",
        answer="Ok.",
        action="approve",
        claimed_proposal_id=first.proposal["proposal_id"],
    )
    assert foreign.outcome == "ignored"
    repository = PostgresMemoryRepository(database_url)
    owned = repository.find_pending("session-pending", datetime.now(timezone.utc))
    assert owned is not None
    assert str(owned["proposal_id"]) == first.proposal["proposal_id"]
    assert repository.find_proposal("session-other", first.proposal["proposal_id"]) is None
    assert _counts(database_url)["memories"] == 0


def test_expired_pending_cannot_be_approved(database_url: str) -> None:
    saved = _pending(database_url)
    assert saved.proposal is not None
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                update agent_memory.proposals
                set pending_until = %(past)s
                where proposal_id = %(proposal_id)s
                """,
                {
                    "past": datetime.now(timezone.utc) - timedelta(days=1),
                    "proposal_id": saved.proposal["proposal_id"],
                },
            )
        connection.commit()
    finally:
        connection.close()
    decided = _decisions(database_url).decide(
        session_id="session-pending",
        origin_trace_id="trace-expired",
        question="Yes, remember that.",
        answer="Ok.",
        action="approve",
    )
    assert decided.outcome in {"ignored", "expired"}
    assert _counts(database_url)["memories"] == 0
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select status from agent_memory.proposals where proposal_id = %s",
                (saved.proposal["proposal_id"],),
            )
            status = cursor.fetchone()
    finally:
        connection.close()
    assert status == ("discarded",)


def test_reject_edit_and_approve_persist(database_url: str) -> None:
    rejected = _pending(database_url, session_id="session-reject")
    assert rejected.proposal is not None
    result = _decisions(database_url).decide(
        session_id="session-reject",
        origin_trace_id="trace-reject",
        question="No, don't remember that.",
        answer="Understood.",
        action="reject",
    )
    assert result.outcome == "rejected"
    assert _counts(database_url)["memories"] == 0
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select status from agent_memory.proposals where proposal_id = %s",
                (rejected.proposal["proposal_id"],),
            )
            status = cursor.fetchone()
            cursor.execute(
                "select outcome, actor_id, actor_type from agent_memory.decisions"
            )
            decision = cursor.fetchone()
            cursor.execute("select reason_code, outcome from agent_memory.audit_events")
            audits = cursor.fetchall()
    finally:
        connection.close()
    assert status == ("rejected",)
    assert decision == ("reject", None, "unauthenticated_session")
    assert ("rejected",) in {(row[1],) for row in audits}
    assert "Wednesday" not in str(audits)

    edited = _pending(database_url, session_id="session-edit")
    assert edited.proposal is not None
    revision = _decisions(database_url).decide(
        session_id="session-edit",
        origin_trace_id="trace-edit",
        question="Edit that to Thursday.",
        answer="Revised.",
        action="edit",
        revision={
            "location": "El Poblado",
            "category": "suppliers",
            "subject": "vegetable supplier",
            "fact_text": "The vegetable supplier delivers on Thursday.",
            "rationale": "Manager edit.",
        },
    )
    assert revision.outcome == "edited"
    assert revision.proposal is not None
    assert revision.proposal["proposal_id"] != edited.proposal["proposal_id"]
    assert _counts(database_url)["memories"] == 0
    approved = _decisions(database_url).decide(
        session_id="session-edit",
        origin_trace_id="trace-approve-edit",
        question="Yes, remember that.",
        answer="Ok.",
        action="approve",
    )
    assert approved.outcome == "approved"
    memories = _store(database_url).retrieve("El Poblado", subject="vegetable supplier")
    assert len(memories) == 1
    assert memories[0].fact_text.endswith("Thursday.")
    assert memories[0].verification_status == "unverified"
    again = _decisions(database_url).decide(
        session_id="session-edit",
        origin_trace_id="trace-approve-again",
        question="Yes, remember that.",
        answer="Ok.",
        action="approve",
    )
    assert again.outcome in {"ignored", "duplicate_noop"}
    assert len(_store(database_url).retrieve("El Poblado", subject="vegetable supplier")) == 1


def test_approve_pending_creates_one_unverified_memory(database_url: str) -> None:
    pending = _pending(database_url, session_id="session-approve")
    assert pending.saved
    decided = _decisions(database_url).decide(
        session_id="session-approve",
        origin_trace_id="trace-approve",
        question="Yes, remember that.",
        answer="Okay.",
        action="approve",
    )
    assert decided.outcome == "approved"
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select verification_status, status, verification_ref from agent_memory.memories"
            )
            memories = cursor.fetchall()
            cursor.execute(
                "select status from agent_memory.proposals where session_id = %s",
                ("session-approve",),
            )
            statuses = [row[0] for row in cursor.fetchall()]
    finally:
        connection.close()
    assert memories == [("unverified", "active", "BRS-000111")]
    assert statuses == ["approved"]


def test_concurrent_pending_inserts_and_approvals(database_url: str) -> None:
    barrier = Barrier(2)
    saved: list[bool] = []
    errors: list[BaseException] = []

    def insert_pending(session: str, trace: str) -> None:
        store = _proposals(database_url)
        barrier.wait(timeout=5)
        try:
            result = store.consider(
                session_id=session,
                origin_trace_id=trace,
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
            saved.append(result.saved)
        except MemoryUnavailable as exc:
            errors.append(exc)

    threads = [
        Thread(target=insert_pending, args=("session-race", f"trace-race-{index}"))
        for index in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                select count(*) from agent_memory.proposals
                where session_id = 'session-race' and status = 'pending'
                """
            )
            pending_count = cursor.fetchone()
    finally:
        connection.close()
    assert pending_count == (1,)
    assert saved.count(True) == 1

    approve_barrier = Barrier(2)
    outcomes: list[str] = []

    def approve() -> None:
        store = _decisions(database_url)
        approve_barrier.wait(timeout=5)
        try:
            result = store.decide(
                session_id="session-race",
                origin_trace_id=uuid4().hex,
                question="Yes, remember that.",
                answer="Ok.",
                action="approve",
            )
            outcomes.append(result.outcome)
        except MemoryUnavailable as exc:
            outcomes.append(str(exc.reason))

    threads = [Thread(target=approve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("approved") == 1
    assert len(_store(database_url).retrieve("El Poblado", subject="vegetable supplier")) == 1
    assert _counts(database_url)["memories"] == 1


def test_decision_audit_failure_leaves_proposal_pending(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from services.agent.memory import postgres as postgres_module

    pending = _pending(database_url, session_id="session-audit-fail")
    assert pending.proposal is not None
    real_insert = postgres_module._insert

    def fail_audit(cursor: Any, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
        if table == "audit_events":
            raise RuntimeError("audit failed")
        real_insert(cursor, table, columns, rows)

    monkeypatch.setattr(postgres_module, "_insert", fail_audit)
    with pytest.raises(MemoryUnavailable):
        _decisions(database_url).decide(
            session_id="session-audit-fail",
            origin_trace_id="trace-audit-fail",
            question="Yes, remember that.",
            answer="Ok.",
            action="approve",
        )
    connection = psycopg.connect(database_url)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "select status from agent_memory.proposals where proposal_id = %s",
                (pending.proposal["proposal_id"],),
            )
            status = cursor.fetchone()
            cursor.execute("select count(*) from agent_memory.memories")
            memories = cursor.fetchone()
            cursor.execute("select count(*) from agent_memory.decisions")
            decisions = cursor.fetchone()
    finally:
        connection.close()
    assert status == ("pending",)
    assert memories == (0,)
    assert decisions == (0,)


def test_answer_path_loads_only_active_memory_for_the_resolved_restaurant(
    database_url: str,
) -> None:
    from services.agent.memory.context import ACTIVE_SOURCE, PENDING_SOURCE, load_answer_memory_context

    store = _store(database_url)
    _create(store, fact_text="The vegetable supplier delivers on Wednesday.")
    _create(
        store,
        location="Laureles",
        category="hours",
        subject="weekend closing",
        fact_text="Laureles closes at 11 PM on weekends.",
    )
    superseded = _create(
        store,
        subject="meat supplier",
        fact_text="Meat arrives on Monday.",
    )
    store.supersede(
        superseded,
        session_id="session-1",
        origin_trace_id=uuid4().hex,
        fact_text="Meat arrives on Tuesday.",
    )
    pending = _pending(database_url, session_id="session-answer")
    assert pending.proposal is not None

    context = load_answer_memory_context(
        question="At El Poblado, what day does the vegetable supplier deliver?",
        session_id="session-answer",
        memories=store,
        pending=PostgresMemoryRepository(database_url),
    )
    assert context.location_key == "Brasaland El Poblado"
    active_text = "\n".join(chunk["text"] for chunk in context.active_chunks)
    lowered = active_text.casefold()
    assert "vegetable supplier delivers on wednesday" in lowered
    assert "laureles closes" not in lowered
    assert "meat arrives on monday" not in lowered
    assert all(chunk["source_document"] == ACTIVE_SOURCE for chunk in context.active_chunks)
    assert context.pending_chunk is not None
    assert context.pending_chunk["source_document"] == PENDING_SOURCE
    assert "Not operational guidance" in context.pending_chunk["text"]
    assert _counts(database_url)["memories"] == 4

    foreign = load_answer_memory_context(
        question="At El Poblado, what day does the vegetable supplier deliver?",
        session_id="session-other",
        memories=store,
        pending=PostgresMemoryRepository(database_url),
    )
    assert foreign.pending_chunk is None

    city = load_answer_memory_context(
        question="In Medellín, what day does the vegetable supplier deliver?",
        session_id="session-answer",
        memories=store,
        pending=PostgresMemoryRepository(database_url),
    )
    assert city.location_key is None
    assert city.active_chunks == []
    assert city.pending_chunk is not None
