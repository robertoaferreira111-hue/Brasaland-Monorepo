"""Postgres checkpointer for Part 3, in schema ``rfp_checkpoint``.

Uses LangGraph ``PostgresSaver`` (psycopg 3, the driver already used by the
API). Tables are ``checkpoints``, ``checkpoint_blobs``, ``checkpoint_writes``,
and ``checkpoint_migrations``. They live in ``rfp_checkpoint``, not
``rfp_intake`` and not ``public``. The session ``search_path`` is set on the
checkpointer connection only.

``setup()`` is idempotent. A new ``PostgresSaver`` opened against the same
database reads checkpoints written by a previous process. Thread ids from
``threads.py`` keep concurrent tickets and departments apart.

This module does not compile a graph and does not call ``interrupt``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql

CHECKPOINT_SCHEMA = "rfp_checkpoint"


def _with_search_path(database_url: str, schema: str) -> str:
    parts = urlsplit(database_url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "options"]
    query.append(("options", f"-csearch_path={schema}"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def ensure_checkpoint_schema(database_url: str) -> None:
    """Create ``rfp_checkpoint`` if it is missing. Does not touch other schemas."""
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(
            sql.SQL("create schema if not exists {}").format(
                sql.Identifier(CHECKPOINT_SCHEMA)
            )
        )


@contextmanager
def open_checkpointer(database_url: str) -> Iterator[PostgresSaver]:
    """Open a Postgres saver, run ``setup()``, and close the connection."""
    ensure_checkpoint_schema(database_url)
    uri = _with_search_path(database_url, CHECKPOINT_SCHEMA)
    with PostgresSaver.from_conn_string(uri) as saver:
        saver.setup()
        yield saver
