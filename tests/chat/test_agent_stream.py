"""Phase 2 chat streaming. The live provider is never called."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import data.pipelines.rag as rag
import pytest
from fastapi.testclient import TestClient

from app.chat.holdback import GuardBlocked, Holdback
from app.chat.store import store
from app.chat.turn import cancel_generation, start_turn
from services.agent.chat_stream import AnswerExtractor

OWNER = "owner.stream@brasaland.com"
PASSWORD = "secret-pass"
LOCATION = "Brasaland El Poblado"


def _login(client: TestClient) -> str:
    created = client.post("/users", json={"email": OWNER, "password": PASSWORD})
    assert created.status_code == 201
    signed = client.post("/auth/login", json={"email": OWNER, "password": PASSWORD})
    assert signed.status_code == 200
    return signed.json()["access_token"]


def _session(client: TestClient, token: str) -> str:
    response = client.post(
        "/chat/sessions",
        headers={"Authorization": f"Bearer {token}"},
        json={"location_id": LOCATION},
    )
    assert response.status_code == 200
    return response.json()["session_id"]


def _collect_until(socket, event_name: str, limit: int = 20) -> list[dict]:
    events = []
    for _ in range(limit):
        item = socket.receive_json()
        events.append(item)
        if item.get("event") == event_name:
            return events
    raise AssertionError(f"did not receive {event_name}")


@pytest.fixture()
def live_turn(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.routers.chat.start_turn", start_turn)
    monkeypatch.setattr(
        "services.agent.nodes.rag.retrieve",
        lambda question: [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ],
    )
    return monkeypatch


def test_tokens_arrive_before_the_fake_provider_finishes(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()

    def fake_stream(*_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"Hello'
        started.set()
        release.wait(timeout=2)
        yield ' there","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.stream_answer", fake_stream)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        assert socket.receive_json()["event"] == "user_message"
        assert started.wait(timeout=2)
        first = socket.receive_json()
        release.set()
        rest = _collect_until(socket, "generation_completed")
    assert first["event"] == "token_chunk"
    assert "Hello" in first["data"]["token"]
    assert "memory_action" not in first["data"]["token"]
    assert rest[-1]["event"] == "generation_completed"
    stored = store.get(session_id)
    assert stored is not None
    assert stored.messages[-1].content == "Hello there"
    assert stored.messages[-1].status == "completed"


def test_bare_number_does_not_hold_the_rest_of_a_short_reply() -> None:
    holdback = Holdback()
    released = holdback.push("Gold starts at 50")
    assert "Gold starts at" in released
    assert holdback.released.startswith("Gold starts at")
    rest = holdback.push(" points.")
    rest += holdback.finish()
    assert holdback.released == "Gold starts at 50 points."
    assert "50" in (released + rest)


def test_quantity_with_unit_still_holds_the_recipe_window() -> None:
    holdback = Holdback()
    assert holdback.push("Use 2 kg") == ""
    with pytest.raises(GuardBlocked):
        holdback.push(" of salt in the mix")
        holdback.finish()


def test_final_suffix_is_streamed_before_completion(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    def fake_stream(*_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"Hello there","memory_action":"none"}'

    def fake_memory(state, config, session_id, evaluation):
        del state, config, session_id, evaluation
        return "Hello there\n\nShould I remember this for Brasaland El Poblado? note", None

    live_turn.setattr("services.agent.nodes.rag.stream_answer", fake_stream)
    live_turn.setattr("services.agent.nodes._memory_turn", fake_memory)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        events = _collect_until(socket, "generation_completed", limit=40)
    streamed = "".join(
        item["data"]["token"] for item in events if item.get("event") == "token_chunk"
    )
    stored = store.get(session_id)
    assert stored is not None
    assert streamed == stored.messages[-1].content
    snapshot = store.snapshot(session_id)
    assert snapshot is not None
    payload, _seq = snapshot
    assert payload["messages"][-1]["content"] == streamed
    assert "Should I remember this" in streamed
    assert events[-1]["event"] == "generation_completed"


def test_list_answer_is_readable_text_without_evaluation_fields(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    def fake_stream(*_args: object, **_kwargs: object) -> Iterator[str]:
        yield (
            '{"answer":["expiration","kitchen error","unexplained shrinkage"],'
            '"memory_action":"none","proposal":null}'
        )

    live_turn.setattr("services.agent.nodes.rag.stream_answer", fake_stream)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        events = _collect_until(socket, "generation_completed", limit=40)
    streamed = "".join(
        item["data"]["token"] for item in events if item.get("event") == "token_chunk"
    )
    stored = store.get(session_id)
    assert stored is not None
    assert streamed == stored.messages[-1].content
    assert "expiration" in streamed
    assert "kitchen error" in streamed
    assert "unexplained shrinkage" in streamed
    assert "memory_action" not in streamed
    assert "proposal" not in streamed
    assert not streamed.strip().startswith("{")


def test_readable_chat_answer_hides_evaluation_fields() -> None:
    from app.chat.visible import readable_chat_answer

    raw = (
        '{"answer":["expiration","kitchen error"],'
        '"memory_action":"propose","proposal":{"fact_text":"secret"}}'
    )
    text = readable_chat_answer(raw)
    assert text == "expiration\nkitchen error"
    assert "memory_action" not in text
    assert "secret" not in text
    assert readable_chat_answer("Gold starts at 50 points.") == "Gold starts at 50 points."


def test_guard_holds_a_violation_split_across_segments() -> None:
    holdback = Holdback()
    assert holdback.push("The ") == "The "
    assert holdback.push("pay") == ""
    with pytest.raises(GuardBlocked) as caught:
        holdback.push("roll is confidential")
        holdback.finish()
    assert "payroll" not in caught.value.refusal.casefold()


def test_json_extractor_handles_split_escapes() -> None:
    extractor = AnswerExtractor()
    pieces: list[str] = []
    for chunk in ['{"answer":"Line', "\\", 'nTwo","memory_action":"none"}']:
        pieces.extend(extractor.feed(chunk))
    pieces.extend(extractor.finish())
    assert "".join(pieces) == "Line\nTwo"
    assert "memory_action" not in "".join(pieces)


def test_cancel_unblocks_a_blocked_provider_read() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    accepted: list[socket.socket] = []

    def serve() -> None:
        conn, _addr = server.accept()
        accepted.append(conn)
        time.sleep(5)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    client = socket.create_connection(("127.0.0.1", port), timeout=2)
    handle = rag.StreamHandle()

    class _Resp:
        def __init__(self, sock: socket.socket) -> None:
            self.fp = self
            self.raw = self
            self._sock = sock

        def close(self) -> None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass

        def readline(self) -> bytes:
            return self._sock.recv(1)

    wrapped = _Resp(client)
    handle.attach(wrapped)
    blocked = threading.Event()
    finished = threading.Event()

    def reader() -> None:
        blocked.set()
        try:
            wrapped.readline()
        except Exception:
            pass
        finished.set()

    worker = threading.Thread(target=reader)
    worker.start()
    assert blocked.wait(timeout=1)
    started = time.monotonic()
    handle.cancel()
    assert finished.wait(timeout=1)
    assert time.monotonic() - started < 1
    worker.join(timeout=1)
    server.close()
    for conn in accepted:
        conn.close()


def test_provider_failure_sends_safe_error_and_session_stays_usable(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> Iterator[str]:
        raise rag.AnswerError("secret-token-should-not-leak")
        yield ""  # pragma: no cover

    live_turn.setattr("services.agent.nodes.rag.stream_answer", boom)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        events = _collect_until(socket, "error")
        error = events[-1]
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "Are you there?"},
            }
        )
        follow = socket.receive_json()
    assert error["data"]["code"] == "generation_failed"
    assert "secret-token" not in error["data"]["message"]
    assert follow["event"] in {"user_message", "error"}


def test_second_user_message_during_generation_is_rejected(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    hold = threading.Event()

    def slow(*_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"Wait'
        hold.wait(timeout=2)
        yield 'ing","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.stream_answer", slow)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        assert socket.receive_json()["event"] == "user_message"
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "second"},
            }
        )
        busy = None
        for _ in range(8):
            item = socket.receive_json()
            if item.get("event") == "error":
                busy = item
                break
        hold.set()
        _collect_until(socket, "generation_completed")
    assert busy is not None
    assert busy["data"]["code"] == "generation_in_progress"
    stored = store.get(session_id)
    assert stored is not None
    assert [message.content for message in stored.messages if message.role == "user"] == [
        "How many points for Gold?"
    ]


def test_cancel_generation_is_available(client: TestClient) -> None:
    del client
    cancel_generation("chat_missing")


def test_output_blocked_replaces_stored_reply_and_session_stays_usable(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    from services.agent.harness.responses import CONFIDENTIAL_REFUSAL

    def blocked(*_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"The payroll total is 12000.","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.stream_answer", blocked)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        events = _collect_until(socket, "error")
        error = events[-1]
        socket.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "Are you there?"},
            }
        )
        follow = socket.receive_json()
    stored = store.get(session_id)
    assert stored is not None
    assistant = [message for message in stored.messages if message.role == "assistant"][0]
    assert error["data"]["code"] == "output_blocked"
    assert error["data"]["message"] == CONFIDENTIAL_REFUSAL
    assert assistant.content == CONFIDENTIAL_REFUSAL
    assert "payroll" not in assistant.content.casefold()
    assert follow["event"] in {"user_message", "error"}
