"""Chat tests import the FastAPI app from services/api."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_API = _ROOT / "services" / "api"
if str(_API) not in sys.path:
    sys.path.insert(0, str(_API))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

os.environ.setdefault("JWT_SECRET", "test-secret-key-for-auth-suite-32b")


@pytest.fixture()
def auth_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "auth.json"
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", db_path)
    return db_path


@pytest.fixture(autouse=True)
def isolate_chat(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.telemetry.persist_telemetry_event", lambda **kwargs: None)
    monkeypatch.setattr("app.routers.chat.start_turn", lambda session_id, question: None)
    from app.chat.bus import bus
    from app.chat.store import store
    from app.chat.turn import reset_for_tests

    store.reset_for_tests()
    bus.reset_for_tests()
    reset_for_tests()
    yield
    store.reset_for_tests()
    bus.reset_for_tests()
    reset_for_tests()


@pytest.fixture()
def client(auth_db_path: Path):
    from fastapi.testclient import TestClient

    from app.main import app

    del auth_db_path
    with TestClient(app) as test_client:
        yield test_client
