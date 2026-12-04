"""Postgres repository for agent_memory.

One connection per call, same pattern as services/job_runner. This module does
not import the FastAPI app and does not talk to Qdrant.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

from services.agent.memory.models import Batch, MemoryUnavailable

_REPO = Path(__file__).resolve().parents[3]
_API_ROOT = _REPO / "services" / "api"


def load_database_url() -> str | None:
    for path in (_REPO / ".env" / "local", _REPO / ".env", _API_ROOT / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)
    raw = os.getenv("DATABASE_URL")
    if raw is None or raw.strip() == "":
        return None
    return raw


class PostgresMemoryRepository:
    """Reads and commits agent_memory rows."""

    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url

    def _connect(self) -> Any:
        url = self._database_url if self._database_url is not None else load_database_url()
        if not url:
            raise MemoryUnavailable("DATABASE_URL is not set")
        try:
            return psycopg.connect(url, connect_timeout=3, row_factory=dict_row)
        except Exception as exc:
            raise MemoryUnavailable("storage_unavailable") from exc

    def find_active(
        self, location_key: str, category: str, subject_key: str
    ) -> dict[str, Any] | None:
        sql = """
            select * from agent_memory.memories
            where location_key = %(location_key)s
              and category = %(category)s
              and subject_key = %(subject_key)s
              and status = 'active'
              and (expires_at is null or expires_at > now())
        """
        return self._one(
            sql,
            {
                "location_key": location_key,
                "category": category,
                "subject_key": subject_key,
            },
        )

    def list_active(
        self,
        location_key: str,
        category: str | None,
        subject_key: str | None,
    ) -> list[dict[str, Any]]:
        sql = """
            select * from agent_memory.memories
            where location_key = %(location_key)s
              and status = 'active'
              and (expires_at is null or expires_at > now())
              and (%(category)s::text is null or category = %(category)s)
              and (%(subject_key)s::text is null or subject_key = %(subject_key)s)
            order by category, subject_key
        """
        return self._all(
            sql,
            {
                "location_key": location_key,
                "category": category,
                "subject_key": subject_key,
            },
        )

    def get(self, memory_id: str) -> dict[str, Any] | None:
        return self._one(
            "select * from agent_memory.memories where memory_id = %(memory_id)s",
            {"memory_id": memory_id},
        )

    def find_memory_for_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        return self._one(
            """
            select * from agent_memory.memories
            where proposal_id = %(proposal_id)s
            order by version desc
            limit 1
            """,
            {"proposal_id": proposal_id},
        )

    def find_proposal(
        self, session_id: str, proposal_id: str
    ) -> dict[str, Any] | None:
        return self._one(
            """
            select * from agent_memory.proposals
            where session_id = %(session_id)s
              and proposal_id = %(proposal_id)s
            """,
            {"session_id": session_id, "proposal_id": proposal_id},
        )

    def find_pending(self, session_id: str, now: datetime) -> dict[str, Any] | None:
        rows = self._all(
            """
            select * from agent_memory.proposals
            where session_id = %(session_id)s
              and status = 'pending'
              and pending_until > %(now)s
            """,
            {"session_id": session_id, "now": now},
        )
        if len(rows) > 1:
            raise MemoryUnavailable("pending proposal conflict")
        return rows[0] if rows else None

    def discard_expired(self, session_id: str, now: datetime) -> None:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    update agent_memory.proposals
                    set status = 'discarded', updated_at = %(now)s
                    where session_id = %(session_id)s
                      and status = 'pending'
                      and pending_until <= %(now)s
                    returning proposal_id
                    """,
                    {"session_id": session_id, "now": now},
                )
                expired = cursor.fetchall()
                for row in expired:
                    cursor.execute(
                        f"insert into agent_memory.audit_events ({', '.join(_AUDIT_COLUMNS)}) "
                        f"values ({', '.join(f'%({name})s' for name in _AUDIT_COLUMNS)})",
                        {
                            "event_id": str(uuid4()),
                            "occurred_at": now,
                            "event_type": "pending_expired",
                            "proposal_id": row["proposal_id"],
                            "memory_id": None,
                            "session_id": session_id,
                            "actor_id": None,
                            "actor_type": "unauthenticated_session",
                            "outcome": "discarded",
                            "reason_code": "pending_expired",
                        },
                    )
            connection.commit()
        except MemoryUnavailable:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise MemoryUnavailable("storage_unavailable") from exc
        finally:
            connection.close()

    def insert_audit(self, audit: dict[str, Any]) -> None:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                _insert(cursor, "audit_events", _AUDIT_COLUMNS, [audit])
            connection.commit()
        except MemoryUnavailable:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise MemoryUnavailable("storage_unavailable") from exc
        finally:
            connection.close()

    def insert_pending(self, proposal: dict[str, Any], audit: dict[str, Any]) -> None:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                _insert(cursor, "proposals", _PROPOSAL_COLUMNS, [proposal])
                _insert(cursor, "audit_events", _AUDIT_COLUMNS, [audit])
            connection.commit()
        except MemoryUnavailable:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise MemoryUnavailable("storage_unavailable") from exc
        finally:
            connection.close()

    def commit(self, batch: Batch) -> None:
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                for row in batch.proposal_updates:
                    cursor.execute(_PROPOSAL_STATUS, row)
                    if cursor.rowcount != 1:
                        raise MemoryUnavailable("proposal status was not updated")
                _insert(cursor, "proposals", _PROPOSAL_COLUMNS, batch.proposals)
                _insert(cursor, "decisions", _DECISION_COLUMNS, batch.decisions)
                for row in batch.supersede:
                    cursor.execute(_SUPERSEDE, row)
                    if cursor.rowcount != 1:
                        raise MemoryUnavailable("active row was not updated")
                for row in batch.expire:
                    cursor.execute(_EXPIRE, row)
                    if cursor.rowcount != 1:
                        raise MemoryUnavailable("active row was not expired")
                # The partial unique index checks each statement, so the previous
                # active row must already be superseded or expired.
                _insert(cursor, "memories", _MEMORY_COLUMNS, batch.memories)
                for row in batch.verify:
                    cursor.execute(_VERIFY, row)
                    if cursor.rowcount != 1:
                        raise MemoryUnavailable("verification status was not updated")
                _insert(cursor, "audit_events", _AUDIT_COLUMNS, batch.audits)
                _insert(
                    cursor,
                    "consolidations",
                    _CONSOLIDATION_COLUMNS,
                    batch.consolidations,
                )
            connection.commit()
        except MemoryUnavailable:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise MemoryUnavailable("storage_unavailable") from exc
        finally:
            connection.close()

    def _one(self, sql: str, params: dict[str, Any]) -> dict[str, Any] | None:
        try:
            connection = self._connect()
        except MemoryUnavailable:
            raise
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                row = cursor.fetchone()
            return dict(row) if row else None
        except MemoryUnavailable:
            raise
        except Exception as exc:
            raise MemoryUnavailable("storage_unavailable") from exc
        finally:
            connection.close()

    def _all(self, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            connection = self._connect()
        except MemoryUnavailable:
            raise
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, params)
                return [dict(row) for row in cursor.fetchall()]
        except MemoryUnavailable:
            raise
        except Exception as exc:
            raise MemoryUnavailable("storage_unavailable") from exc
        finally:
            connection.close()


def _insert(cursor: Any, table: str, columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    names = ", ".join(columns)
    holders = ", ".join(f"%({name})s" for name in columns)
    statement = f"insert into agent_memory.{table} ({names}) values ({holders})"
    for row in rows:
        cursor.execute(statement, {name: row[name] for name in columns})


_PROPOSAL_COLUMNS = (
    "proposal_id",
    "session_id",
    "operation",
    "location_key",
    "category",
    "subject_key",
    "subject_display",
    "proposed_text",
    "language",
    "rationale",
    "target_memory_id",
    "verification_status",
    "verification_ref",
    "status",
    "supersedes_proposal_id",
    "origin_trace_id",
    "created_at",
    "updated_at",
    "pending_until",
)
_DECISION_COLUMNS = (
    "decision_id",
    "proposal_id",
    "session_id",
    "actor_id",
    "actor_type",
    "outcome",
    "trace_id",
    "decided_at",
)
_MEMORY_COLUMNS = (
    "memory_id",
    "location_key",
    "category",
    "subject_key",
    "subject_display",
    "fact_text",
    "language",
    "status",
    "verification_status",
    "verification_ref",
    "verification_process",
    "verification_updated_at",
    "proposal_id",
    "origin_trace_id",
    "approved_session_id",
    "actor_id",
    "actor_type",
    "approved_at",
    "created_at",
    "updated_at",
    "version",
    "supersedes_memory_id",
    "superseded_by_memory_id",
    "review_due_at",
    "expires_at",
)
_AUDIT_COLUMNS = (
    "event_id",
    "occurred_at",
    "event_type",
    "proposal_id",
    "memory_id",
    "session_id",
    "actor_id",
    "actor_type",
    "outcome",
    "reason_code",
)
_CONSOLIDATION_COLUMNS = (
    "consolidation_id",
    "location_key",
    "category",
    "subject_key",
    "trigger",
    "action",
    "source_memory_id",
    "result_memory_id",
    "proposal_id",
    "started_at",
    "finished_at",
)
_PROPOSAL_STATUS = """
    update agent_memory.proposals
    set status = %(status)s,
        updated_at = %(updated_at)s
    where proposal_id = %(proposal_id)s
      and session_id = %(session_id)s
      and status = %(expected_status)s
"""
_SUPERSEDE = """
    update agent_memory.memories
    set status = 'superseded',
        superseded_by_memory_id = %(superseded_by_memory_id)s,
        updated_at = %(updated_at)s
    where memory_id = %(memory_id)s and status = 'active'
"""
_VERIFY = """
    update agent_memory.memories
    set verification_status = %(verification_status)s,
        verification_ref = %(verification_ref)s,
        verification_process = %(verification_process)s,
        verification_updated_at = %(verification_updated_at)s,
        updated_at = %(updated_at)s
    where memory_id = %(memory_id)s
      and status = 'active'
      and verification_status = %(expected_status)s
"""
_EXPIRE = """
    update agent_memory.memories
    set status = 'expired',
        expires_at = %(expires_at)s,
        updated_at = %(updated_at)s
    where memory_id = %(memory_id)s and status = 'active'
"""
