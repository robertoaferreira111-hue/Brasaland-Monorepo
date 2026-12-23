"""Phase 1 chat session, WebSocket auth, pub/sub, and rehydrate.

The support agent is not called. A test-only fake producer publishes tokens.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.chat.auth import CLOSE_FORBIDDEN, CLOSE_UNAUTHENTICATED, CLOSE_UNKNOWN_SESSION
from app.chat.bus import bus, channel_name
from app.chat.log_redact import TokenRedactFilter, redact_token
from app.chat.producer import (
    complete_fake_reply,
    interrupt_fake_reply,
    publish_token_chunk,
    start_fake_reply,
)
from app.chat.store import store
from app.security import ALGORITHM, SECRET_KEY

OWNER = "owner.chat@brasaland.com"
OTHER = "other.chat@brasaland.com"
PASSWORD = "secret-pass"
LOCATION = "Brasaland El Poblado"


def _register_and_login(client: TestClient, email: str) -> str:
    created = client.post("/users", json={"email": email, "password": PASSWORD})
    assert created.status_code == 201
    signed = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert signed.status_code == 200
    return signed.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_session(client: TestClient, token: str, location_id: str = LOCATION) -> dict:
    response = client.post(
        "/chat/sessions",
        headers=_auth(token),
        json={"location_id": location_id},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _close_code(client: TestClient, url: str) -> int:
    with pytest.raises(WebSocketDisconnect) as caught:
        with client.websocket_connect(url) as socket:
            socket.receive_json()
    return int(caught.value.code)


def test_create_session_requires_jwt_and_returns_briefing_fields(client: TestClient) -> None:
    missing = client.post("/chat/sessions", json={"location_id": LOCATION})
    assert missing.status_code == 401
    token = _register_and_login(client, OWNER)
    body = _create_session(client, token)
    assert set(body) == {
        "session_id",
        "agent_id",
        "user_id",
        "location_id",
        "status",
        "created_at",
    }
    assert body["agent_id"] == "manager_support"
    assert body["user_id"] == OWNER
    assert body["location_id"] == LOCATION
    assert body["status"] == "active"
    assert body["session_id"].startswith("chat_")
    assert body["created_at"]


def test_location_list_requires_jwt_and_returns_canonical_names(client: TestClient) -> None:
    missing = client.get("/chat/locations")
    assert missing.status_code == 401
    token = _register_and_login(client, OWNER)
    response = client.get("/chat/locations", headers=_auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["locations"][0] == "Brasaland El Poblado"
    assert "Brasaland International Drive" in body["locations"]
    assert len(body["locations"]) == 14


def test_unknown_location_is_rejected(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    response = client.post(
        "/chat/sessions",
        headers=_auth(token),
        json={"location_id": "loc_co_01"},
    )
    assert response.status_code == 400


def test_session_ids_are_not_reused_after_store_reset(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    first = _create_session(client, token)["session_id"]
    store.reset_for_tests()
    second = _create_session(client, token)["session_id"]
    assert first != second
    assert store.get(first) is None


def test_missing_invalid_unknown_and_non_owner_close_with_distinct_codes(
    client: TestClient,
) -> None:
    owner_token = _register_and_login(client, OWNER)
    other_token = _register_and_login(client, OTHER)
    session_id = _create_session(client, owner_token)["session_id"]

    missing = _close_code(client, f"/chat/ws/{session_id}")
    invalid = _close_code(client, f"/chat/ws/{session_id}?token=not-a-jwt")
    unknown = _close_code(client, f"/chat/ws/chat_missing?token={owner_token}")
    forbidden = _close_code(client, f"/chat/ws/{session_id}?token={other_token}")

    assert missing == CLOSE_UNAUTHENTICATED
    assert invalid == CLOSE_UNAUTHENTICATED
    assert unknown == CLOSE_UNKNOWN_SESSION
    assert forbidden == CLOSE_FORBIDDEN
    assert len({CLOSE_UNAUTHENTICATED, CLOSE_UNKNOWN_SESSION, CLOSE_FORBIDDEN}) == 3


def test_auth_frame_is_accepted_and_snapshot_is_first(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    with client.websocket_connect(f"/chat/ws/{session_id}") as socket:
        socket.send_json({"token": token})
        snapshot = socket.receive_json()
    assert snapshot == {
        "event": "session_snapshot",
        "data": {"session_id": session_id, "messages": []},
    }


def test_user_message_is_stored_once_and_seen_by_two_subscribers(
    client: TestClient,
) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    url = f"/chat/ws/{session_id}?token={token}"
    with client.websocket_connect(url) as first, client.websocket_connect(url) as second:
        assert first.receive_json()["event"] == "session_snapshot"
        assert second.receive_json()["event"] == "session_snapshot"
        first.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "Need the close checklist."},
            }
        )
        left = first.receive_json()
        right = second.receive_json()
    assert left == right == {
        "event": "user_message",
        "data": {"session_id": session_id, "text": "Need the close checklist."},
    }
    stored = store.get(session_id)
    assert stored is not None
    assert len(stored.messages) == 1
    assert stored.messages[0].role == "user"
    assert stored.messages[0].content == "Need the close checklist."
    assert stored.messages[0].status == "completed"
    assert stored.messages[0].message_id.startswith("msg_")


def test_fake_producer_tokens_reach_both_subscribers_in_order(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    url = f"/chat/ws/{session_id}?token={token}"
    with client.websocket_connect(url) as first, client.websocket_connect(url) as second:
        first.receive_json()
        second.receive_json()
        message_id = start_fake_reply(session_id)
        publish_token_chunk(session_id, message_id, "For", 1)
        publish_token_chunk(session_id, message_id, " you", 2)
        complete_fake_reply(session_id, message_id)
        first_events = [first.receive_json() for _ in range(3)]
        second_events = [second.receive_json() for _ in range(3)]
    assert first_events == second_events
    assert first_events[0] == {
        "event": "token_chunk",
        "data": {"session_id": session_id, "token": "For", "sequence": 1},
    }
    assert first_events[1]["data"]["token"] == " you"
    assert first_events[2] == {
        "event": "generation_completed",
        "data": {"session_id": session_id, "message_id": message_id},
    }


def test_reconnect_restores_history_and_partial_reply(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    url = f"/chat/ws/{session_id}?token={token}"
    with client.websocket_connect(url) as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "What is the waste rule?"},
            }
        )
        socket.receive_json()
        message_id = start_fake_reply(session_id)
        publish_token_chunk(session_id, message_id, "Log", 1)
        socket.receive_json()
    with client.websocket_connect(url) as socket:
        snapshot = socket.receive_json()
        publish_token_chunk(session_id, message_id, " waste", 2)
        live = socket.receive_json()
    messages = snapshot["data"]["messages"]
    assert snapshot["event"] == "session_snapshot"
    assert messages[0]["content"] == "What is the waste rule?"
    assert messages[1]["message_id"] == message_id
    assert messages[1]["content"] == "Log"
    assert messages[1]["status"] == "streaming"
    assert live == {
        "event": "token_chunk",
        "data": {"session_id": session_id, "token": " waste", "sequence": 2},
    }


def test_malformed_input_does_not_crash_and_interrupt_shape(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    url = f"/chat/ws/{session_id}?token={token}"
    with client.websocket_connect(url) as socket:
        socket.receive_json()
        socket.send_text("not-json")
        error = socket.receive_json()
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Miami",
                },
            }
        )
        interrupted = socket.receive_json()
        message_id = start_fake_reply(session_id)
        interrupt_fake_reply(session_id, message_id)
        marked = socket.receive_json()
    assert error["event"] == "error"
    assert error["data"]["session_id"] == session_id
    assert interrupted == {
        "event": "interrupt_requested",
        "data": {"session_id": session_id, "new_input": "wait, I asked about Miami"},
    }
    assert marked == {
        "event": "generation_interrupted",
        "data": {
            "session_id": session_id,
            "message_id": message_id,
            "status": "interrupted",
        },
    }


def test_expired_token_stops_further_input(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    url = f"/chat/ws/{session_id}?token={token}"
    with client.websocket_connect(url) as socket:
        socket.receive_json()
        monkeypatch.setattr("app.routers.chat.token_expired", lambda exp: True)
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "should not store"},
            }
        )
        with pytest.raises(WebSocketDisconnect) as caught:
            socket.receive_json()
    assert caught.value.code == CLOSE_UNAUTHENTICATED
    stored = store.get(session_id)
    assert stored is not None
    assert stored.messages == []


def test_token_query_is_redacted_from_logs() -> None:
    raw = "GET /chat/ws/chat_1?token=super-secret-jwt HTTP/1.1"
    assert "super-secret-jwt" not in redact_token(raw)
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=raw,
        args=(),
        exc_info=None,
    )
    assert TokenRedactFilter().filter(record) is True
    assert "super-secret-jwt" not in record.getMessage()


def test_app_import_keeps_uvicorn_access_logging_enabled(client: TestClient) -> None:
    del client
    access = logging.getLogger("uvicorn.access")
    error = logging.getLogger("uvicorn.error")
    assert access.handlers
    assert error.handlers
    assert access.level <= logging.INFO
    assert error.level <= logging.INFO
    assert any(isinstance(item, TokenRedactFilter) for item in access.filters)
    assert any(isinstance(item, TokenRedactFilter) for item in error.filters)


def test_channel_name_and_slow_subscriber_do_not_block_publish(client: TestClient) -> None:
    del client
    assert channel_name("chat_abc") == "chat.chat_abc"
    bus.maxsize = 1
    _sid, queue = bus.subscribe("chat_slow")
    started = time.monotonic()
    for index in range(5):
        bus.publish("chat_slow", {"event": "token_chunk", "data": {"n": index}, "_seq": index})
    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    time.sleep(0.05)
    assert queue.qsize() <= 1
    bus.maxsize = 512


def test_slow_subscriber_closes_with_1013(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    bus.maxsize = 1
    try:
        with client.websocket_connect(f"/chat/ws/{session_id}") as socket:
            socket.send_json({"token": token})
            assert socket.receive_json()["event"] == "session_snapshot"
            for index in range(8):
                bus.publish(
                    session_id,
                    {
                        "event": "token_chunk",
                        "data": {"session_id": session_id, "token": str(index), "sequence": index},
                        "_seq": 100 + index,
                    },
                )
            with pytest.raises(WebSocketDisconnect) as caught:
                for _ in range(12):
                    socket.receive_json()
            assert int(caught.value.code) == 1013
    finally:
        bus.maxsize = 512


def test_expired_handshake_token_closes_unauthenticated(client: TestClient) -> None:
    token = _register_and_login(client, OWNER)
    session_id = _create_session(client, token)["session_id"]
    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": OWNER,
            "type": "access",
            "iat": int((now - timedelta(hours=2)).timestamp()),
            "exp": int((now - timedelta(minutes=1)).timestamp()),
            "jti": "expired",
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    if not isinstance(expired, str):
        expired = expired.decode("utf-8")
    assert _close_code(client, f"/chat/ws/{session_id}?token={expired}") == CLOSE_UNAUTHENTICATED
