"""SQLModel engine/session for RFP intake.

Uses the same ``DATABASE_URL`` source as the rest of the backend
(``app.config.get_settings().database_url`` / ``data.pipelines.db.connect``).
TinyDB is not used. Raw ``psycopg`` remains available for other domains;
RFP tables go through SQLModel sessions from this module.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlmodel import Session, create_engine

_API = Path(__file__).resolve().parents[3] / "services" / "api"
if str(_API) not in sys.path:
    sys.path.insert(0, str(_API))

_engine: Any | None = None


def database_url() -> str:
    from app.config import get_settings

    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def get_engine() -> Any:
    """Return a process-wide SQLAlchemy engine for ``DATABASE_URL``."""
    global _engine
    if _engine is None:
        _engine = create_engine(database_url(), pool_pre_ping=True)
    return _engine


def reset_engine() -> None:
    """Drop the cached engine (tests that change ``DATABASE_URL``)."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


@contextmanager
def session() -> Iterator[Session]:
    """Yield a SQLModel session bound to the shared engine."""
    with Session(get_engine()) as db:
        yield db
