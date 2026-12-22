"""Authenticated SSE stream for rfp_ticket_created.

httpx's ASGI transport buffers the body until the app returns, so an open
stream is exercised against a real Uvicorn socket instead.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from queue import Queue

import httpx
import jwt
import pytest
import uvicorn

from app.events.bus import bus
from app.main import app
from app.security import ALGORITHM, SECRET_KEY
from tests.support import signed_token

_EMAIL = "sse-staff@brasaland.com"
_PASSWORD = "secret-pass"
_KEYS = [
    "ticket_id",
    "rfp_id",
    "client_name",
    "location",
    "service_type",
    "status",
    "created_at",
]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture()
def server(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")
    bus.reset_for_tests()
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        timeout_graceful_shutdown=1,
    )
    running = uvicorn.Server(config)
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            httpx.get(f"http://127.0.0.1:{port}/health", timeout=0.2)
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        running.should_exit = True
        thread.join(timeout=2)
        raise RuntimeError("SSE test server did not start")
    yield port
    running.should_exit = True
    thread.join(timeout=2)
    if thread.is_alive():
        running.force_exit = True
        thread.join(timeout=2)
    assert not thread.is_alive()
    bus.reset_for_tests()


def _payload() -> dict:
    return {
        "ticket_id": "11111111-1111-1111-1111-111111111111",
        "rfp_id": "22222222-2222-2222-2222-222222222222",
        "client_name": "Andes Tech Solutions",
        "location": None,
        "service_type": "recurring_catering",
        "status": "analyzing",
        "created_at": "2026-07-24T14:32:00Z",
    }


def _access_token(*, expires_in: int, subject: str = _EMAIL) -> str:
    now = int(time.time())
    encoded = jwt.encode(
        {
            "sub": subject,
            "type": "access",
            "jti": f"sse-{now}-{expires_in}",
            "iat": now - 10,
            "exp": now + expires_in,
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    return encoded if isinstance(encoded, str) else encoded.decode("utf-8")


def _client(port: int) -> httpx.Client:
    return httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        timeout=httpx.Timeout(5.0, read=3.0),
    )


def _staff_token(email: str = _EMAIL) -> str:
    """Insert the staff row on this thread and sign a token locally.

    Stream tests do not need the register or login routes. The staff row is
    written here so each case starts from a known account.
    """
    from app.database import create_user, open_db, users_table
    from app.models import RegisterUser

    database = open_db()
    try:
        create_user(
            users_table(database),
            RegisterUser(email=email, password=_PASSWORD),
        )
    finally:
        database.close()
    return signed_token(email, "access", minutes_until_expiry=30)


def _parse_data(frame: str) -> dict:
    assert frame.startswith("event: rfp_ticket_created\n")
    line = frame.split("\n", 1)[1]
    assert line.startswith("data: ")
    return json.loads(line.removeprefix("data: ").strip())


def _take(response: httpx.Response, count: int) -> list[str]:
    frames: list[str] = []
    buf = ""
    for chunk in response.iter_text():
        buf += chunk
        while "\n\n" in buf:
            frame, buf = buf.split("\n\n", 1)
            frames.append(frame + "\n\n")
            if len(frames) >= count:
                return frames
    return frames


def _reader(response: httpx.Response) -> tuple[Queue[str | None], threading.Thread]:
    frames: Queue[str | None] = Queue()

    def pump() -> None:
        buf = ""
        try:
            for chunk in response.iter_text():
                buf += chunk
                while "\n\n" in buf:
                    frame, buf = buf.split("\n\n", 1)
                    frames.put(frame + "\n\n")
        except (httpx.HTTPError, OSError):
            return
        finally:
            frames.put(None)

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    return frames, thread


def _next_frame(frames: Queue[str | None], timeout: float = 2) -> str:
    item = frames.get(timeout=timeout)
    assert item is not None
    return item


def _disconnect_stream(response: httpx.Response) -> None:
    """Drop the TCP connection while another thread is blocked reading it.

    On Linux, Response.close() leaves a concurrent iter_text() blocked, the
    server still sees an open socket, and the subscriber remains until the
    client read timeout or the next keepalive. shutdown() delivers the
    disconnect immediately.
    """
    stream = response.extensions.get("network_stream")
    sock = None if stream is None else stream.get_extra_info("socket")
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    response.close()


def _wait_for_subscribers(expected: int, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if bus.subscriber_count() == expected:
            return
        time.sleep(0.01)
    assert bus.subscriber_count() == expected


def test_stream_rejects_missing_non_bearer_and_expired_tokens(server: int) -> None:
    with _client(server) as client:
        missing = client.get("/events/stream")
        assert missing.status_code == 401
        assert missing.json()["detail"] == "Not authenticated"
        basic = client.get("/events/stream", headers={"Authorization": "Basic abc"})
        assert basic.status_code == 401
        assert basic.json()["detail"] == "Not authenticated"
        expired = client.get(
            "/events/stream",
            headers={
                "Authorization": (
                    "Bearer "
                    + signed_token(_EMAIL, "access", minutes_until_expiry=-5)
                )
            },
        )
        assert expired.status_code == 401
        assert expired.json()["detail"] == "Session expired"


def test_stream_frames_keepalive_and_ends_at_expiry(
    server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.routers.events.KEEPALIVE_SECONDS", 0.05)
    token = _staff_token()
    with _client(server) as client:
        with client.stream(
            "GET",
            "/events/stream",
            headers={"Authorization": f"Bearer {token}"},
        ) as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            assert response.headers["cache-control"] == "no-cache"
            assert response.headers["x-accel-buffering"] == "no"
            assert _take(response, 2) == [": connected\n\n", ": keepalive\n\n"]

        monkeypatch.setattr("app.routers.events.KEEPALIVE_SECONDS", 30)
        short = _access_token(expires_in=2)
        started = time.monotonic()
        with client.stream(
            "GET",
            "/events/stream",
            headers={"Authorization": f"Bearer {short}"},
        ) as response:
            assert response.status_code == 200
            # Read until the server closes the body at token expiry.
            frames = _take(response, 20)
        assert frames == [": connected\n\n"]
        assert time.monotonic() - started < 4


def test_one_event_reaches_each_subscriber_and_disconnect_cleans_up(server: int) -> None:
    token = _staff_token()
    with _client(server) as client:
        headers = {"Authorization": f"Bearer {token}"}
        with client.stream("GET", "/events/stream", headers=headers) as first:
            with client.stream("GET", "/events/stream", headers=headers) as second:
                assert first.status_code == 200
                assert second.status_code == 200
                first_frames, first_thread = _reader(first)
                second_frames, second_thread = _reader(second)
                assert _next_frame(first_frames) == ": connected\n\n"
                assert _next_frame(second_frames) == ": connected\n\n"
                assert bus.subscriber_count() == 2

                def fire() -> None:
                    bus.publish(_payload())

                thread = threading.Thread(target=fire)
                started = time.monotonic()
                thread.start()
                thread.join(timeout=1)
                assert not thread.is_alive()
                assert time.monotonic() - started < 0.5
                left = _parse_data(_next_frame(first_frames))
                right = _parse_data(_next_frame(second_frames))
                _disconnect_stream(second)
                second_thread.join(timeout=2)
                _wait_for_subscribers(1)
                thread = threading.Thread(target=fire)
                thread.start()
                thread.join(timeout=1)
                again = _parse_data(_next_frame(first_frames))
                # A full queue must not block the intake-side publisher.
                started = time.monotonic()
                fillers = [
                    threading.Thread(target=fire) for _ in range(bus.maxsize + 4)
                ]
                for filler in fillers:
                    filler.start()
                for filler in fillers:
                    filler.join(timeout=1)
                    assert not filler.is_alive()
                assert time.monotonic() - started < 1
                _disconnect_stream(first)
                first_thread.join(timeout=2)
        _wait_for_subscribers(0)
        assert left == right == _payload()
        assert list(left) == _KEYS
        assert left["status"] == "analyzing"
        assert again == _payload()


def test_closed_stream_does_not_block_server_shutdown(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An idle stream is cancelled when Uvicorn is asked to exit."""
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "shutdown.json")
    port = _free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        timeout_graceful_shutdown=1,
    )
    running = uvicorn.Server(config)
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            httpx.get(f"http://127.0.0.1:{port}/health", timeout=0.2)
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        running.should_exit = True
        raise RuntimeError("shutdown server did not start")
    try:
        token = _staff_token("shutdown-staff@brasaland.com")
        with _client(port) as client:
            with client.stream(
                "GET",
                "/events/stream",
                headers={"Authorization": f"Bearer {token}"},
            ) as response:
                frames, reader = _reader(response)
                assert _next_frame(frames) == ": connected\n\n"
                assert bus.subscriber_count() >= 1
                running.should_exit = True
                thread.join(timeout=3)
                assert not thread.is_alive()
                response.close()
                reader.join(timeout=2)
    finally:
        running.should_exit = True
        running.force_exit = True
        thread.join(timeout=2)
