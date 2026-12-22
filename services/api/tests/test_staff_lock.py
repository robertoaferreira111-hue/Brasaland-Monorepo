"""Staff TinyDB lock must survive FastAPI yield-dependency thread hops.

Uvicorn can enter a yield dependency on one worker thread and exit it on
another. A lock that only the owner thread can release stays held, and later
authenticated requests stop responding. Stream authentication must also wait
for that lock off the event loop, or /health cannot be scheduled.
"""

from __future__ import annotations

import contextvars
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
import pytest
import uvicorn

from app.database import (
    _db_lock,
    create_user,
    db_request_id,
    get_refresh_table,
    get_users_table,
    lookup_user_by_email,
    open_db,
    users_table,
)
from app.events.bus import bus
from app.main import app
from app.models import RegisterUser
from tests.support import signed_token

_EMAIL = "lock-staff@brasaland.com"
_PASSWORD = "secret-pass"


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
        raise RuntimeError("staff-lock test server did not start")
    yield port
    running.should_exit = True
    thread.join(timeout=2)
    if thread.is_alive():
        running.force_exit = True
        thread.join(timeout=1)
    bus.reset_for_tests()


def _seed_staff() -> str:
    database = open_db()
    try:
        create_user(
            users_table(database),
            RegisterUser(email=_EMAIL, password=_PASSWORD),
        )
    finally:
        database.close()
    return signed_token(_EMAIL, "access", minutes_until_expiry=30)


def test_staff_lock_can_be_released_from_another_thread() -> None:
    held = threading.Event()
    owner_may_drop = threading.Event()
    released_elsewhere = threading.Event()

    def holder() -> None:
        _db_lock.acquire()
        held.set()
        owner_may_drop.wait(2)
        if not released_elsewhere.is_set():
            _db_lock.release()

    worker = threading.Thread(target=holder)
    worker.start()
    assert held.wait(2)
    try:
        _db_lock.release()
    except RuntimeError as exc:
        owner_may_drop.set()
        worker.join(timeout=2)
        raise AssertionError(
            "staff lock stayed held after release on another thread"
        ) from exc
    released_elsewhere.set()
    owner_may_drop.set()
    worker.join(timeout=2)
    assert not worker.is_alive()

    acquired = threading.Event()

    def waiter() -> None:
        _db_lock.acquire()
        acquired.set()
        _db_lock.release()

    other = threading.Thread(target=waiter)
    other.start()
    assert acquired.wait(1)
    other.join(timeout=1)


def test_staff_lock_stays_reentrant_on_the_same_thread() -> None:
    _db_lock.acquire()
    _db_lock.acquire()
    _db_lock.release()
    released = threading.Event()

    def waiter() -> None:
        _db_lock.acquire()
        released.set()
        _db_lock.release()

    other = threading.Thread(target=waiter)
    other.start()
    other.join(timeout=0.2)
    still_held = not released.is_set()
    _db_lock.release()
    other.join(timeout=1)
    assert still_held
    assert released.is_set()


def test_users_table_dependency_can_exit_on_another_thread(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")
    _seed_staff()
    generator = get_users_table()
    entered = threading.Event()

    def enter() -> None:
        next(generator)
        entered.set()

    starter = threading.Thread(target=enter)
    starter.start()
    assert entered.wait(2)
    starter.join(timeout=1)
    try:
        generator.close()
    except RuntimeError as exc:
        cleanup_error: list[BaseException] = []

        def close_on_owner() -> None:
            try:
                generator.close()
            except BaseException as close_exc:  # noqa: BLE001
                cleanup_error.append(close_exc)

        closer = threading.Thread(target=close_on_owner)
        closer.start()
        closer.join(timeout=1)
        raise AssertionError(
            "users table dependency could not exit on another thread"
        ) from exc
    found = lookup_user_by_email(_EMAIL)
    assert found is not None
    assert found["email"] == _EMAIL


def test_nested_table_dependencies_can_enter_on_different_threads(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.database.DEFAULT_DB_PATH", tmp_path / "auth.json")
    _seed_staff()
    token = db_request_id.set("nested-lock-request")
    users = get_users_table()
    refresh = get_refresh_table()
    users_entered = threading.Event()
    refresh_entered = threading.Event()
    release_users = threading.Event()
    errors: list[BaseException] = []

    def enter_users() -> None:
        try:
            next(users)
            users_entered.set()
            release_users.wait(2)
            users.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def enter_refresh() -> None:
        try:
            assert users_entered.wait(2)
            next(refresh)
            refresh_entered.set()
            refresh.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    users_context = contextvars.copy_context()
    refresh_context = contextvars.copy_context()
    first = threading.Thread(target=users_context.run, args=(enter_users,))
    second = threading.Thread(target=refresh_context.run, args=(enter_refresh,))
    first.start()
    second.start()
    nested_ok = refresh_entered.wait(1)
    release_users.set()
    first.join(timeout=2)
    second.join(timeout=2)
    db_request_id.reset(token)
    assert nested_ok
    assert errors == []
    found = lookup_user_by_email(_EMAIL)
    assert found is not None
    assert found["email"] == _EMAIL


def test_health_responds_while_stream_auth_waits_for_the_staff_lock(server: int) -> None:
    token = _seed_staff()
    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        _db_lock.acquire()
        held.set()
        release.wait(3)
        _db_lock.release()

    worker = threading.Thread(target=holder)
    worker.start()
    assert held.wait(2)
    stream_error: list[BaseException] = []

    def open_stream() -> None:
        try:
            with httpx.Client(timeout=httpx.Timeout(4.0, read=2.0)) as client:
                with client.stream(
                    "GET",
                    f"http://127.0.0.1:{server}/events/stream",
                    headers={"Authorization": f"Bearer {token}"},
                ) as response:
                    assert response.status_code == 200
                    next(response.iter_text())
        except BaseException as exc:  # noqa: BLE001 — record for the main thread
            stream_error.append(exc)

    stream_thread = threading.Thread(target=open_stream)
    stream_thread.start()
    time.sleep(0.2)
    try:
        health = httpx.get(f"http://127.0.0.1:{server}/health", timeout=1.0)
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
    finally:
        release.set()
        worker.join(timeout=2)
        stream_thread.join(timeout=4)
    assert stream_error == []


def test_overlapping_login_me_and_streams_do_not_freeze_health(server: int) -> None:
    token = _seed_staff()
    headers = {"Authorization": f"Bearer {token}"}
    streams: list[httpx.Response] = []
    clients: list[httpx.Client] = []
    try:
        for _ in range(2):
            client = httpx.Client(
                base_url=f"http://127.0.0.1:{server}",
                timeout=httpx.Timeout(4.0, read=2.0),
            )
            clients.append(client)
            response = client.stream("GET", "/events/stream", headers=headers)
            opened = response.__enter__()
            assert opened.status_code == 200
            streams.append(response)

        def one(kind: str) -> tuple[str, int]:
            with httpx.Client(
                base_url=f"http://127.0.0.1:{server}",
                timeout=httpx.Timeout(3.0, read=3.0),
            ) as client:
                if kind == "login":
                    reply = client.post(
                        "/auth/login",
                        json={"email": _EMAIL, "password": _PASSWORD},
                    )
                else:
                    reply = client.get("/auth/me", headers=headers)
                return kind, reply.status_code

        kinds = ["login", "me"] * 20
        statuses: list[int] = []
        with ThreadPoolExecutor(max_workers=12) as pool:
            futures = [pool.submit(one, kind) for kind in kinds]
            for future in as_completed(futures, timeout=8):
                _kind, status = future.result()
                statuses.append(status)
        assert statuses == [200] * len(kinds)

        health = httpx.get(f"http://127.0.0.1:{server}/health", timeout=2.0)
        assert health.status_code == 200
        me = httpx.get(
            f"http://127.0.0.1:{server}/auth/me",
            headers=headers,
            timeout=2.0,
        )
        assert me.status_code == 200
        assert me.json()["email"] == _EMAIL
        login = httpx.post(
            f"http://127.0.0.1:{server}/auth/login",
            json={"email": _EMAIL, "password": _PASSWORD},
            timeout=2.0,
        )
        assert login.status_code == 200
        wrong = httpx.post(
            f"http://127.0.0.1:{server}/auth/login",
            json={"email": _EMAIL, "password": "wrong-pass"},
            timeout=2.0,
        )
        assert wrong.status_code == 401
        assert wrong.json()["detail"] == "Incorrect email or password"
    finally:
        for response in streams:
            response.__exit__(None, None, None)
        for client in clients:
            client.close()
