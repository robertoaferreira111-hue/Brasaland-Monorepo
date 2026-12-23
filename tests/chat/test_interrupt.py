"""Phase 3 interrupt and redirect. The live provider is never called."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.chat.store import store
from app.chat.turn import combine_agent_input, start_turn

OWNER = "owner.interrupt@brasaland.com"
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


def _collect_until(socket, event_name: str, limit: int = 40) -> list[dict]:
    events = []
    for _ in range(limit):
        item = socket.receive_json()
        events.append(item)
        if item.get("event") == event_name:
            return events
        if item.get("event") == "error":
            raise AssertionError(f"received error while waiting for {event_name}: {item}")
    raise AssertionError(f"did not receive {event_name}")


def _assistant_messages(session_id: str):
    stored = store.get(session_id)
    assert stored is not None
    return [message for message in stored.messages if message.role == "assistant"]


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


def _reply_for(question: str) -> str:
    if "Silver" in question or "silver" in question:
        return "Silver needs 20 points."
    if "Bronze" in question or "bronze" in question:
        return "Bronze starts at 0 points."
    return "Gold starts at 50 points."


def test_interrupt_before_retrieval_never_starts_the_provider(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    provider_calls = {"n": 0}

    def slow_screen(question: str, session_id: str | None):
        del question, session_id
        entered.set()
        release.wait(timeout=2)
        from services.agent.harness.screen import ScreenResult

        return ScreenResult("allow")

    def fake_stream(*_args: object, **_kwargs: object) -> Iterator[str]:
        provider_calls["n"] += 1
        yield '{"answer":"Gold starts at 50 points.","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.screen_question", slow_screen)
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
        assert entered.wait(timeout=2)
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        events = _collect_until(socket, "generation_interrupted")
        release.set()
        rest = _collect_until(socket, "generation_completed")
    names = [item["event"] for item in events]
    assert names[0] == "interrupt_requested"
    assert names[-1] == "generation_interrupted"
    assert "token_chunk" not in names
    assistants = _assistant_messages(session_id)
    assert assistants[0].status == "interrupted"
    assert assistants[0].content == ""
    assert assistants[1].message_id != assistants[0].message_id
    assert rest[-1]["event"] == "generation_completed"
    assert provider_calls["n"] == 1


def test_interrupt_during_retrieval_does_not_start_generation(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    entered = threading.Event()
    release = threading.Event()
    provider_calls = {"n": 0}

    def slow_retrieve(question: str):
        del question
        entered.set()
        release.wait(timeout=2)
        return [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ]

    def fake_stream(*_args: object, **_kwargs: object) -> Iterator[str]:
        provider_calls["n"] += 1
        yield '{"answer":"Silver needs 20 points.","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.retrieve", slow_retrieve)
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
        assert entered.wait(timeout=2)
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        events = _collect_until(socket, "generation_interrupted")
        release.set()
        rest = _collect_until(socket, "generation_completed")
    assert [item["event"] for item in events][-2:] == [
        "interrupt_requested",
        "generation_interrupted",
    ]
    assert provider_calls["n"] == 1
    streamed = "".join(
        item["data"]["token"] for item in rest if item.get("event") == "token_chunk"
    )
    assert "Silver" in streamed


def test_interrupt_before_the_first_token_closes_the_provider(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    opened = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    def blocked_stream(*_args: object, **kwargs) -> Iterator[str]:
        handle = kwargs.get("handle")
        opened.set()
        release.wait(timeout=2)
        if handle is not None and handle.cancelled:
            closed.set()
            import data.pipelines.rag as rag

            raise rag.GenerationCancelled("Generation cancelled")
        yield '{"answer":"Gold starts at 50 points.","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.stream_answer", blocked_stream)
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
        assert opened.wait(timeout=2)
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        events = _collect_until(socket, "generation_interrupted")
        release.set()
        assert closed.wait(timeout=2)
        # The redirected turn uses the same fake stream, which now proceeds.
        rest = _collect_until(socket, "generation_completed")
    assert "token_chunk" not in [item["event"] for item in events]
    assistants = _assistant_messages(session_id)
    assert assistants[0].status == "interrupted"
    assert assistants[0].content == ""
    assert rest[-1]["event"] == "generation_completed"


def test_interrupt_mid_stream_keeps_partial_and_starts_a_new_turn(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    seen_questions: list[str] = []

    def fake_retrieve(question: str):
        seen_questions.append(question)
        return [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ]

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        answer = _reply_for(question)
        if "corrected" not in question:
            yield '{"answer":"Gold'
            started.set()
            release.wait(timeout=2)
            yield ' starts at 50 points.","memory_action":"none"}'
            return
        yield '{"answer":"' + answer + '","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.retrieve", fake_retrieve)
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
        assert first["event"] == "token_chunk"
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        mid = _collect_until(socket, "generation_interrupted")
        release.set()
        rest = _collect_until(socket, "generation_completed")
    assert mid[0]["event"] == "interrupt_requested"
    assert "token_chunk" not in [item["event"] for item in mid]
    assistants = _assistant_messages(session_id)
    assert assistants[0].status == "interrupted"
    assert assistants[0].content == first["data"]["token"] or assistants[0].content.startswith(
        "Gold"
    )
    partial = assistants[0].content
    assert partial
    assert assistants[1].status == "completed"
    assert assistants[1].message_id != assistants[0].message_id
    streamed = "".join(
        item["data"]["token"] for item in rest if item.get("event") == "token_chunk"
    )
    assert streamed == assistants[1].content
    assert "Silver" in streamed
    assert any("corrected" in question and "Gold" in question for question in seen_questions)
    stored = store.get(session_id)
    assert stored is not None
    assert stored.status == "active"
    user_texts = [message.content for message in stored.messages if message.role == "user"]
    assert user_texts == ["How many points for Gold?", "wait, I asked about Silver"]


def test_interrupt_after_completion_starts_a_combined_turn_without_interrupted_event(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake_retrieve(question: str):
        seen.append(question)
        return [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ]

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"' + _reply_for(question) + '","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.retrieve", fake_retrieve)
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
        _collect_until(socket, "generation_completed")
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        events = _collect_until(socket, "generation_completed")
    names = [item["event"] for item in events]
    assert names[0] == "interrupt_requested"
    assert "generation_interrupted" not in names
    assert "Silver" in "".join(
        item["data"]["token"] for item in events if item.get("event") == "token_chunk"
    )
    assert any("Gold" in question and "Silver" in question for question in seen)


def test_repeated_interrupts_keep_the_original_question(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    gates = [threading.Event(), threading.Event()]
    opened = [threading.Event(), threading.Event()]
    seen: list[str] = []

    def fake_retrieve(question: str):
        seen.append(question)
        return [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ]

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        index = 0 if "Silver" not in question and "Bronze" not in question else (
            1 if "Bronze" not in question else 2
        )
        if index < 2:
            opened[index].set()
            gates[index].wait(timeout=2)
        yield '{"answer":"' + _reply_for(question) + '","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.retrieve", fake_retrieve)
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
        socket.receive_json()
        assert opened[0].wait(timeout=2)
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {"session_id": session_id, "new_input": "Silver please"},
            }
        )
        _collect_until(socket, "generation_interrupted")
        gates[0].set()
        assert opened[1].wait(timeout=2)
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {"session_id": session_id, "new_input": "Bronze please"},
            }
        )
        _collect_until(socket, "generation_interrupted")
        gates[1].set()
        rest = _collect_until(socket, "generation_completed")
    assert rest[-1]["event"] == "generation_completed"
    assert any(
        "Gold" in question and "Silver" in question and "Bronze" in question
        for question in seen
    )
    stored = store.get(session_id)
    assert stored is not None
    assert [message.content for message in stored.messages if message.role == "user"] == [
        "How many points for Gold?",
        "Silver please",
        "Bronze please",
    ]


def test_two_subscribers_see_the_same_interrupt_and_one_agent_run(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    calls = {"n": 0}

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        calls["n"] += 1
        if "corrected" not in question:
            yield '{"answer":"Gold'
            started.set()
            release.wait(timeout=2)
            yield ' starts.","memory_action":"none"}'
            return
        yield '{"answer":"Silver needs 20 points.","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.stream_answer", fake_stream)
    token = _login(client)
    session_id = _session(client, token)
    url = f"/chat/ws/{session_id}?token={token}"
    with client.websocket_connect(url) as first, client.websocket_connect(url) as second:
        first.receive_json()
        second.receive_json()
        first.send_json(
            {
                "event": "user_message",
                "data": {"session_id": session_id, "text": "How many points for Gold?"},
            }
        )
        assert first.receive_json()["event"] == "user_message"
        assert second.receive_json()["event"] == "user_message"
        assert started.wait(timeout=2)
        assert first.receive_json()["event"] == "token_chunk"
        assert second.receive_json()["event"] == "token_chunk"
        first.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        left = _collect_until(first, "generation_completed")
        right = _collect_until(second, "generation_completed")
        release.set()
    assert [item["event"] for item in left][:2] == [
        "interrupt_requested",
        "generation_interrupted",
    ]
    assert [item["event"] for item in left] == [item["event"] for item in right]
    assert calls["n"] == 2


def test_cancelled_generation_writes_no_memory(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release = threading.Event()
    writes = {"n": 0}

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        if "corrected" in question:
            yield '{"answer":"Silver needs 20 points.","memory_action":"none"}'
            return
        yield '{"answer":"Gold'
        started.set()
        release.wait(timeout=2)
        yield (
            ' starts.","memory_action":"propose","proposal":'
            '{"location":"Brasaland El Poblado","category":"hours",'
            '"subject":"close","fact_text":"Close at 10","rationale":"said",'
            '"verification_ref":null}}'
        )

    def guarded_memory(state, config, session_id, evaluation):
        del config, session_id
        question = str(state.get("question") or "")
        if "corrected" not in question:
            writes["n"] += 1
            raise AssertionError("memory write after cancel")
        return str(getattr(evaluation, "answer", "")), None

    live_turn.setattr("services.agent.nodes.rag.stream_answer", fake_stream)
    live_turn.setattr("services.agent.nodes._memory_turn", guarded_memory)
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
        socket.receive_json()
        assert started.wait(timeout=2)
        socket.receive_json()
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        _collect_until(socket, "generation_interrupted")
        release.set()
        rest = _collect_until(socket, "generation_completed")
    assert writes["n"] == 0
    assert rest[-1]["event"] == "generation_completed"


def test_disconnect_does_not_cancel_generation(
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
        socket.receive_json()
        assert started.wait(timeout=2)
    release.set()
    deadline = time.monotonic() + 3
    assistant = None
    while time.monotonic() < deadline:
        messages = _assistant_messages(session_id)
        if messages and messages[-1].status == "completed":
            assistant = messages[-1]
            break
        time.sleep(0.05)
    assert assistant is not None
    assert assistant.content == "Hello there"
    assert assistant.status == "completed"


def test_interrupt_while_idle_starts_a_combined_turn(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake_retrieve(question: str):
        seen.append(question)
        return [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ]

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"' + _reply_for(question) + '","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.retrieve", fake_retrieve)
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
        _collect_until(socket, "generation_completed")
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        events = _collect_until(socket, "generation_completed")
    names = [item["event"] for item in events]
    assert names[0] == "interrupt_requested"
    assert "generation_interrupted" not in names
    stored = store.get(session_id)
    assert stored is not None
    assert stored.status == "active"
    assert [message.content for message in stored.messages if message.role == "user"] == [
        "How many points for Gold?",
        "wait, I asked about Silver",
    ]
    assert any("Gold" in question and "Silver" in question for question in seen)


def test_completion_race_never_overwrites_the_partial_or_emits_both_terminals(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        if "corrected" in question:
            yield '{"answer":"Silver needs 20 points.","memory_action":"none"}'
            return
        yield '{"answer":"Gold starts at 50 points.","memory_action":"none"}'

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
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        events = []
        saw_redirect_complete = False
        for _ in range(40):
            item = socket.receive_json()
            events.append(item)
            if item.get("event") == "generation_completed":
                stored = store.get(session_id)
                assert stored is not None
                assistants = [
                    message for message in stored.messages if message.role == "assistant"
                ]
                if len(assistants) >= 2 and assistants[-1].status == "completed":
                    saw_redirect_complete = True
                    break
        assert saw_redirect_complete
    names = [item["event"] for item in events]
    assistants = _assistant_messages(session_id)
    assert assistants[0].status in {"completed", "interrupted"}
    if assistants[0].status == "interrupted":
        assert "generation_interrupted" in names
        assert names.index("interrupt_requested") < names.index("generation_interrupted")
    else:
        assert assistants[0].content == "Gold starts at 50 points."
        assert "generation_interrupted" not in names
    assert assistants[1].status == "completed"
    assert assistants[1].message_id != assistants[0].message_id
    assert "Silver" in assistants[1].content
    snapshot = store.snapshot(session_id)
    assert snapshot is not None
    payload, _seq = snapshot
    stored_assistants = [
        message for message in payload["messages"] if message["role"] == "assistant"
    ]
    assert stored_assistants[0]["content"] == assistants[0].content
    assert stored_assistants[0]["status"] == assistants[0].status
    assert stored_assistants[-1]["content"] == assistants[1].content
    streamed = "".join(
        item["data"]["token"] for item in events if item.get("event") == "token_chunk"
    )
    assert assistants[1].content in streamed


def test_interrupt_on_a_fresh_idle_session_starts_a_normal_turn(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake_retrieve(question: str):
        seen.append(question)
        return [
            {
                "source_document": "loyalty-program",
                "section": "Program tiers",
                "text": "Gold tier starts at 50 points.",
            }
        ]

    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        yield '{"answer":"' + _reply_for(question) + '","memory_action":"none"}'

    live_turn.setattr("services.agent.nodes.rag.retrieve", fake_retrieve)
    live_turn.setattr("services.agent.nodes.rag.stream_answer", fake_stream)
    token = _login(client)
    session_id = _session(client, token)
    with client.websocket_connect(f"/chat/ws/{session_id}?token={token}") as socket:
        socket.receive_json()
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "How many points for Silver?",
                },
            }
        )
        events = _collect_until(socket, "generation_completed")
    names = [item["event"] for item in events]
    assert names[0] == "interrupt_requested"
    assert "generation_interrupted" not in names
    assert seen == ["How many points for Silver?"]
    stored = store.get(session_id)
    assert stored is not None
    assert [message.content for message in stored.messages if message.role == "user"] == [
        "How many points for Silver?"
    ]


def test_interrupt_during_flowing_tokens_publishes_no_old_chunk_after_accept(
    client: TestClient, live_turn: pytest.MonkeyPatch
) -> None:
    def fake_stream(question: str, *_args: object, **_kwargs: object) -> Iterator[str]:
        if "corrected" in question:
            yield '{"answer":"Silver needs 20 points.","memory_action":"none"}'
            return
        parts = ["Gold ", "starts ", "at ", "50 ", "points."]
        body = "".join(parts)
        yield '{"answer":"'
        for part in parts:
            yield part
            time.sleep(0.02)
        yield '","memory_action":"none"}'
        del body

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
        seen = [socket.receive_json()]
        while seen[-1].get("event") != "token_chunk":
            seen.append(socket.receive_json())
        socket.send_json(
            {
                "event": "interrupt_requested",
                "data": {
                    "session_id": session_id,
                    "new_input": "wait, I asked about Silver",
                },
            }
        )
        mid = _collect_until(socket, "generation_interrupted")
        rest = _collect_until(socket, "generation_completed")
    names = [item["event"] for item in mid]
    assert names[0] == "interrupt_requested"
    assert "token_chunk" not in names
    assert rest[-1]["event"] == "generation_completed"
    assistants = _assistant_messages(session_id)
    assert assistants[0].status == "interrupted"
    streamed_after = "".join(
        item["data"]["token"] for item in rest if item.get("event") == "token_chunk"
    )
    assert streamed_after == assistants[1].content
    assert "Silver" in assistants[1].content


def test_combined_input_keeps_original_and_corrections() -> None:
    text = combine_agent_input(
        ["How many points for Gold?", "Silver please", "Bronze please"]
    )
    assert text.startswith("How many points for Gold?")
    assert "Silver please" in text
    assert "Bronze please" in text
    assert "The manager corrected that question: Silver please" in text
    assert "The manager corrected that question: Bronze please" in text
