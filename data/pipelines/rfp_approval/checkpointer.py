"""Postgres checkpointer for Part 3, in schema ``rfp_checkpoint``.

Uses LangGraph ``PostgresSaver`` (psycopg 3, the driver already used by the
API). Tables are ``checkpoints``, ``checkpoint_blobs``, ``checkpoint_writes``,
and ``checkpoint_migrations``. Every statement the saver runs is rewritten so
those names are schema-qualified. A connection whose ``search_path`` is
``public`` still reads and writes ``rfp_checkpoint`` only.

``setup()`` is idempotent. A new saver opened against the same database reads
checkpoints written by a previous process. Thread ids from ``threads.py`` keep
concurrent tickets and departments apart.

This module does not compile a graph and does not call ``interrupt``.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql
from psycopg.rows import dict_row

CHECKPOINT_SCHEMA = "rfp_checkpoint"
CHECKPOINT_POSTGRES_VERSION = "3.2.1"

_CHECKPOINT_TABLES = (
    "checkpoint_migrations",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoints",
)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BARE_TABLE = re.compile(
    r"(?<![\w.\"])(checkpoint_migrations|checkpoint_blobs|checkpoint_writes|checkpoints)\b"
)
_setup_lock = threading.Lock()


class CheckpointSchemaError(RuntimeError):
    """Checkpoint SQL still names a table without ``rfp_checkpoint``."""


def assert_checkpoint_sql_is_qualified(
    statement: str, schema: str = CHECKPOINT_SCHEMA
) -> None:
    """Raise before execute if a checkpoint table name is still unqualified."""
    if not isinstance(statement, str):
        return
    match = _BARE_TABLE.search(statement)
    if match:
        raise CheckpointSchemaError(
            f"refusing unqualified checkpoint table {match.group(1)!r}; "
            f"expected {schema}.{match.group(1)}"
        )


def qualify_checkpoint_sql(statement: str, schema: str = CHECKPOINT_SCHEMA) -> str:
    """Prefix checkpoint table names so they cannot resolve through ``public``."""
    if not isinstance(statement, str):
        return statement
    if not _IDENT.match(schema):
        raise ValueError(f"invalid checkpoint schema {schema!r}")
    qualified = statement
    for table in _CHECKPOINT_TABLES:
        qualified = re.sub(
            rf"(?<![\w.\"]){table}\b",
            f"{schema}.{table}",
            qualified,
        )
    return qualified


class _QualifyingCursor:
    """Delegate to a psycopg cursor after schema-qualifying checkpoint SQL."""

    def __init__(self, cursor: Any, schema: str) -> None:
        self._cursor = cursor
        self._schema = schema

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(query, str):
            query = qualify_checkpoint_sql(query, self._schema)
            assert_checkpoint_sql_is_qualified(query, self._schema)
        return self._cursor.execute(query, *args, **kwargs)

    def executemany(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(query, str):
            query = qualify_checkpoint_sql(query, self._schema)
            assert_checkpoint_sql_is_qualified(query, self._schema)
        return self._cursor.executemany(query, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class SchemaPinnedSaver(PostgresSaver):
    """``PostgresSaver`` whose SQL always names ``rfp_checkpoint``."""

    schema: str

    def __init__(
        self,
        conn: Any,
        pipe: Any | None = None,
        serde: Any | None = None,
        *,
        schema: str = CHECKPOINT_SCHEMA,
    ) -> None:
        super().__init__(conn, pipe=pipe, serde=serde)
        if not _IDENT.match(schema):
            raise ValueError(f"invalid checkpoint schema {schema!r}")
        self.schema = schema

    @contextmanager
    def _cursor(self, *, pipeline: bool = False) -> Iterator[_QualifyingCursor]:
        with super()._cursor(pipeline=pipeline) as cur:
            yield _QualifyingCursor(cur, self.schema)


def ensure_checkpoint_schema(database_url: str) -> None:
    """Create ``rfp_checkpoint`` if it is missing. Does not touch other schemas.

    Concurrent callers (parallel department starts right after a schema drop)
    can still race ``CREATE SCHEMA IF NOT EXISTS`` and raise UniqueViolation;
    treat that as success when the schema is present.
    """
    with psycopg.connect(database_url, autocommit=True) as conn:
        try:
            conn.execute(
                sql.SQL("create schema if not exists {}").format(
                    sql.Identifier(CHECKPOINT_SCHEMA)
                )
            )
        except psycopg.errors.UniqueViolation:
            exists = conn.execute(
                "select 1 from pg_namespace where nspname = %s",
                (CHECKPOINT_SCHEMA,),
            ).fetchone()
            if exists is None:
                raise


@contextmanager
def open_checkpointer(database_url: str) -> Iterator[SchemaPinnedSaver]:
    """Open a schema-pinned saver, run ``setup()``, and close the connection.

    The connection string is not given a ``search_path``. Table names in the
    saver's SQL are qualified with ``rfp_checkpoint`` instead.
    """
    ensure_checkpoint_schema(database_url)
    with psycopg.Connection.connect(
        database_url,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    ) as conn:
        saver = SchemaPinnedSaver(conn)
        with _setup_lock:
            saver.setup()
        yield saver
