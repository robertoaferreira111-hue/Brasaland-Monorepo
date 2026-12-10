"""Human approval gate: interrupt, resume, isolation, restart, schema pin.

Postgres cases use ``RFP_INTAKE_TEST_DATABASE_URL`` (the name contains
``test``). LLM calls are stubbed. No live model call is made.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlmodel import select

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from app.config import clear_settings_cache  # noqa: E402
from data.pipelines.rfp_approval.checkpointer import (  # noqa: E402
    CHECKPOINT_SCHEMA,
    open_checkpointer,
    qualify_checkpoint_sql,
)
from data.pipelines.rfp_approval.graph import (  # noqa: E402
    ApprovalGateError,
    compile_approval_graph,
    resume_approval,
    start_approval,
)
from data.pipelines.rfp_approval.models import ApprovalDecision  # noqa: E402
from data.pipelines.rfp_approval.threads import department_thread_id  # noqa: E402
from data.pipelines.rfp_intake.constants import DEPARTMENTS  # noqa: E402
from data.pipelines.rfp_intake.db import reset_engine, session  # noqa: E402
from data.pipelines.rfp_intake.migrations import RFP_MIGRATIONS  # noqa: E402
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)

_SHARED = {"", "brasaland", "postgres", "template0", "template1"}
_PUBLIC_TABLES = (
    "checkpoint_writes",
    "checkpoint_blobs",
    "checkpoint_migrations",
    "checkpoints",
)


def _database_url() -> str:
    url = os.environ.get("RFP_INTAKE_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("RFP_INTAKE_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/").split("?")[0]
    if name in _SHARED or "test" not in name.casefold():
        pytest.fail(f"refusing database {name or '(empty)'}")
    return url


def _apply(conn, paths) -> None:
    for path in paths:
        conn.exec_driver_sql(path.read_text(encoding="utf-8"))


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch):
    url = _database_url()
    monkeypatch.setenv("DATABASE_URL", url)
    clear_settings_cache()
    reset_engine()
    eng = create_engine(url, pool_pre_ping=True)
    with eng.begin() as conn:
        conn.exec_driver_sql("drop schema if exists rfp_intake cascade")
        _apply(conn, RFP_MIGRATIONS)
    yield eng
    reset_engine()
    eng.dispose()
    clear_settings_cache()


def _url() -> str:
    return os.environ["DATABASE_URL"]


def _seed(*departments: str, status: str = "under_evaluation"):
    with session() as db:
        ticket = Ticket.create(
            raw_pdf_path="data/raw/rfp/approval.pdf",
            synthesizer_payload={"departments_needed": list(departments)},
        )
        ticket.set_part2_status(status)
        db.add(ticket)
        db.flush()
        db.add(
            RfpMetadata.create(
                ticket_id=ticket.ticket_id,
                client_name="Andes Tech Solutions",
                departments_needed=list(departments),
                budget_range=None,
            )
        )
        for department_id in departments:
            db.add(
                DepartmentSection.create(
                    ticket_id=ticket.ticket_id,
                    department_id=department_id,
                    key_aspects=["offer validity"],
                    prompt_context="The client asked for a staffed counter.",
                    draft_content=f"Original {department_id} draft.",
                    evaluation_results={
                        "department_id": department_id,
                        "needs_human_review": True,
                        "iterations": 3,
                        "final": True,
                        "overall_pass": False,
                        "feedback_for_generator": "capped",
                    },
                )
            )
        db.commit()
        return ticket.ticket_id


def _config(ticket_id, department_id: str) -> dict:
    return {
        "configurable": {
            "thread_id": department_thread_id(ticket_id, department_id),
            "checkpoint_ns": "",
        }
    }


def _snapshot(ticket_id, department_id: str):
    with open_checkpointer(_url()) as saver:
        graph = compile_approval_graph(saver, chat=None, max_change_rounds=1)
        return graph.get_state(_config(ticket_id, department_id))


def _section(ticket_id, department_id: str) -> tuple:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        return (
            row.approval_status,
            row.approver,
            row.approved_at,
            row.draft_content,
            (row.evaluation_results or {}).get("needs_human_review"),
        )


def _decisions(ticket_id) -> list[tuple]:
    with session() as db:
        rows = db.exec(
            select(ApprovalDecision)
            .where(ApprovalDecision.ticket_id == ticket_id)
            .order_by(ApprovalDecision.created_at, ApprovalDecision.decision_id)
        ).all()
        return [
            (row.department_id, row.decision, row.actor, row.comment)
            for row in rows
        ]


def _ticket(ticket_id) -> tuple:
    with session() as db:
        row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        return (row.status, row.waiting_for_approval_at, row.done_at)


def _fingerprint(ticket_id, department_id: str) -> dict:
    snap = _snapshot(ticket_id, department_id)
    configurable = (snap.config or {}).get("configurable") or {}
    return {
        "checkpoint_id": configurable.get("checkpoint_id"),
        "next": snap.next,
        "interrupted": bool(snap.interrupts),
        "section": _section(ticket_id, department_id),
        "decisions": [
            row for row in _decisions(ticket_id) if row[0] == department_id
        ],
        "ticket": _ticket(ticket_id),
    }


def _chat(calls: list[dict]):
    def chat(**kwargs):
        calls.append(kwargs)
        return {
            "draft_markdown": (
                "Revised department section. consistent quality, warm experience, "
                "and speed of service. The offer is valid for 30 days from issuance."
            ),
            "open_questions": [],
        }

    return chat


def _checkpoint(marker: str) -> dict:
    return {
        "v": 4,
        "ts": "2026-12-10T15:00:00.000000+00:00",
        "id": str(uuid4()),
        "channel_values": {"marker": marker},
        "channel_versions": {"marker": 1},
        "versions_seen": {"__input__": {}},
    }


def _drop_public_decoys(url: str) -> None:
    with create_engine(url).begin() as conn:
        for table in _PUBLIC_TABLES:
            conn.exec_driver_sql(f"drop table if exists public.{table}")


def test_qualify_checkpoint_sql_pins_schema_and_is_idempotent() -> None:
    raw = (
        "INSERT INTO checkpoints (thread_id) VALUES (%s); "
        "INSERT INTO checkpoint_blobs (thread_id) VALUES (%s); "
        "SELECT v FROM checkpoint_migrations; "
        "DELETE FROM checkpoint_writes WHERE thread_id = %s; "
        "CREATE INDEX IF NOT EXISTS checkpoints_thread_id_idx ON checkpoints(thread_id);"
    )
    once = qualify_checkpoint_sql(raw)
    assert "rfp_checkpoint.checkpoints" in once
    assert "rfp_checkpoint.checkpoint_blobs" in once
    assert "rfp_checkpoint.checkpoint_migrations" in once
    assert "rfp_checkpoint.checkpoint_writes" in once
    assert "checkpoints_thread_id_idx" in once
    assert "rfp_checkpoint.checkpoints_thread_id_idx" not in once
    assert "public." not in once
    assert qualify_checkpoint_sql(once) == once


def test_checkpointer_writes_rfp_checkpoint_when_search_path_is_public() -> None:
    url = _database_url()
    thread = f"pin-{uuid4()}"
    config = {"configurable": {"thread_id": thread, "checkpoint_ns": ""}}
    try:
        with open_checkpointer(url) as saver:
            for table in _PUBLIC_TABLES:
                saver.conn.execute(f"DROP TABLE IF EXISTS public.{table}")
            for table in (
                "checkpoints",
                "checkpoint_blobs",
                "checkpoint_writes",
                "checkpoint_migrations",
            ):
                saver.conn.execute(
                    f"CREATE TABLE public.{table} "
                    f"(LIKE {CHECKPOINT_SCHEMA}.{table} INCLUDING ALL)"
                )
            saver.conn.execute(
                """
                INSERT INTO public.checkpoints
                    (thread_id, checkpoint_ns, checkpoint_id, checkpoint, metadata)
                VALUES (%s, '', %s, %s::jsonb, %s::jsonb)
                """,
                ("decoy", "decoy-1", "{}", "{}"),
            )
            saver.conn.execute("SET search_path TO public")
            visible = saver.conn.execute("SHOW search_path").fetchone()
            assert "public" in str(visible["search_path"])
            saver.put(config, _checkpoint("pinned"), {}, {})
            loaded = saver.get_tuple(config)
        assert loaded is not None
        assert loaded.checkpoint["channel_values"]["marker"] == "pinned"
        with open_checkpointer(url) as again:
            again.conn.execute("SET search_path TO public")
            restarted = again.get_tuple(config)
        assert restarted is not None
        assert restarted.checkpoint["channel_values"]["marker"] == "pinned"
        with create_engine(url).connect() as conn:
            public_rows = conn.exec_driver_sql(
                "select count(*) from public.checkpoints where thread_id = %(thread)s",
                {"thread": thread},
            ).scalar()
            pinned_rows = conn.exec_driver_sql(
                "select count(*) from rfp_checkpoint.checkpoints where thread_id = %(thread)s",
                {"thread": thread},
            ).scalar()
            decoy = conn.exec_driver_sql(
                "select count(*) from public.checkpoints where thread_id = 'decoy'"
            ).scalar()
            public_blobs = conn.exec_driver_sql(
                "select count(*) from public.checkpoint_blobs where thread_id = %(thread)s",
                {"thread": thread},
            ).scalar()
        assert public_rows == 0
        assert pinned_rows >= 1
        assert decoy == 1
        assert public_blobs == 0
    finally:
        _drop_public_decoys(url)


def test_start_interrupts_with_the_stored_evaluation(engine) -> None:
    ticket_id = _seed("marketing", status="needs_human_review")
    pauses = start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    assert len(pauses) == 1
    pause = pauses[0]
    assert pause.interrupted is True
    assert pause.phase == "awaiting"
    assert pause.blocking is False
    assert pause.approval_status is None
    assert pause.change_rounds == 0
    assert pause.change_limit_reached is False
    payload = pause.payload or {}
    assert payload["ticket_id"] == str(ticket_id)
    assert payload["department_id"] == "marketing"
    assert payload["owner"] == DEPARTMENTS["marketing"].owner
    assert payload["draft"] == "Original marketing draft."
    assert payload["evaluation"]["needs_human_review"] is True
    assert payload["evaluation"]["iterations"] == 3
    assert payload["evaluation"]["final"] is True
    assert payload["needs_human_review"] is True
    assert payload["change_rounds"] == 0
    status, waiting_at, done_at = _ticket(ticket_id)
    assert status == "waiting_for_approval"
    assert waiting_at is not None
    assert done_at is None
    assert _decisions(ticket_id) == []


def test_double_start_does_not_duplicate_state(engine) -> None:
    ticket_id = _seed("marketing", "operaciones")
    first = start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    waiting_at = _ticket(ticket_id)[1]
    second = start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    assert [item.checkpoint_id for item in second] == [
        item.checkpoint_id for item in first
    ]
    assert [item.thread_id for item in second] == [item.thread_id for item in first]
    assert all(item.interrupted for item in second)
    assert _decisions(ticket_id) == []
    assert _section(ticket_id, "marketing")[0] is None
    assert _section(ticket_id, "operaciones")[0] is None
    assert _ticket(ticket_id) == ("waiting_for_approval", waiting_at, None)


def test_invalid_decision_leaves_checkpoint_and_database_unchanged(engine) -> None:
    ticket_id = _seed("marketing")
    start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    owner = DEPARTMENTS["marketing"].owner
    before = _fingerprint(ticket_id, "marketing")
    url = _url()
    with pytest.raises(ApprovalGateError, match="invalid decision"):
        resume_approval(ticket_id, "marketing", "hold", owner, database_url=url)
    with pytest.raises(ApprovalGateError, match="cannot decide"):
        resume_approval(
            ticket_id,
            "marketing",
            "approve",
            DEPARTMENTS["operaciones"].owner,
            database_url=url,
        )
    with pytest.raises(ApprovalGateError, match="non-empty comment"):
        resume_approval(
            ticket_id,
            "marketing",
            "request_changes",
            owner,
            comment="   ",
            database_url=url,
        )
    assert _fingerprint(ticket_id, "marketing") == before

    resume_approval(ticket_id, "marketing", "approve", owner, database_url=url)
    finished = _fingerprint(ticket_id, "marketing")
    with pytest.raises(ApprovalGateError, match="not awaiting"):
        resume_approval(ticket_id, "marketing", "reject", owner, database_url=url)
    assert _fingerprint(ticket_id, "marketing") == finished
    assert finished["interrupted"] is False
    assert finished["ticket"][0] == "waiting_for_approval"


def test_request_changes_regenerates_then_stops_at_the_limit(engine) -> None:
    ticket_id = _seed("marketing")
    calls: list[dict] = []
    start_approval(
        ticket_id,
        database_url=_url(),
        chat=_chat(calls),
        max_change_rounds=1,
    )
    owner = DEPARTMENTS["marketing"].owner
    comment = "Name the offer window in the first paragraph."
    paused = resume_approval(
        ticket_id,
        "marketing",
        "request_changes",
        owner,
        comment=comment,
        database_url=_url(),
        chat=_chat(calls),
        max_change_rounds=1,
    )
    assert paused.interrupted is True
    assert paused.phase == "awaiting"
    assert paused.change_rounds == 1
    assert paused.change_limit_reached is True
    assert paused.approval_status == "changes_requested"
    assert paused.payload is not None
    assert paused.payload["change_limit_reached"] is True
    assert paused.payload["draft"].startswith("Revised department section.")
    assert isinstance(paused.payload["evaluation"]["needs_human_review"], bool)
    generator_users = [
        call.get("user", "")
        for call in calls
        if "Original marketing draft." in call.get("user", "")
    ]
    assert generator_users
    assert comment in generator_users[0]
    assert _section(ticket_id, "marketing")[3].startswith("Revised department section.")
    assert _decisions(ticket_id) == [
        ("marketing", "changes_requested", owner, comment)
    ]
    assert _ticket(ticket_id)[0] == "waiting_for_approval"

    blocked = _fingerprint(ticket_id, "marketing")
    calls_before_limit = len(calls)
    with pytest.raises(ApprovalGateError, match="change-request limit reached"):
        resume_approval(
            ticket_id,
            "marketing",
            "request_changes",
            owner,
            comment="One more pass",
            database_url=_url(),
            chat=_chat(calls),
            max_change_rounds=1,
        )
    assert _fingerprint(ticket_id, "marketing") == blocked
    assert len(calls) == calls_before_limit
    approved = resume_approval(
        ticket_id,
        "marketing",
        "approve",
        owner,
        comment="Accept the revision",
        database_url=_url(),
        chat=_chat(calls),
        max_change_rounds=1,
    )
    assert approved.interrupted is False
    assert approved.phase == "approved"
    assert approved.blocking is False
    assert approved.approval_status == "approved"
    assert _section(ticket_id, "marketing")[1] == owner
    assert _section(ticket_id, "marketing")[2] is not None
    assert _ticket(ticket_id)[0] == "waiting_for_approval"
    assert [row[1] for row in _decisions(ticket_id)] == [
        "changes_requested",
        "approved",
    ]


def test_reject_is_terminal_and_blocks_later_synthesis(engine) -> None:
    ticket_id = _seed("marketing")
    start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    owner = DEPARTMENTS["marketing"].owner
    done = resume_approval(
        ticket_id,
        "marketing",
        "reject",
        owner,
        comment="The section misses the brand terms.",
        database_url=_url(),
    )
    assert done.interrupted is False
    assert done.phase == "rejected"
    assert done.blocking is True
    assert done.approval_status == "rejected"
    snap = _snapshot(ticket_id, "marketing")
    assert snap.interrupts == ()
    assert snap.next == ()
    assert snap.values["phase"] == "rejected"
    assert snap.values["blocking"] is True
    status, approver, approved_at, _draft, _flag = _section(ticket_id, "marketing")
    assert status == "rejected"
    assert approver == owner
    assert approved_at is not None
    assert _decisions(ticket_id) == [
        (
            "marketing",
            "rejected",
            owner,
            "The section misses the brand terms.",
        )
    ]
    assert _ticket(ticket_id) == (
        "waiting_for_approval",
        _ticket(ticket_id)[1],
        None,
    )


def test_departments_pause_independently(engine) -> None:
    ticket_id = _seed("marketing", "operaciones")
    entered: list[str] = []
    barrier = threading.Barrier(2)

    def _enter(department_id: str) -> None:
        entered.append(department_id)
        barrier.wait(timeout=5)

    pauses = start_approval(
        ticket_id,
        database_url=_url(),
        chat=_chat([]),
        on_department_enter=_enter,
    )
    by_id = {pause.department_id: pause for pause in pauses}
    assert set(entered) == {"marketing", "operaciones"}
    assert by_id["marketing"].interrupted is True
    assert by_id["operaciones"].interrupted is True
    assert by_id["marketing"].thread_id != by_id["operaciones"].thread_id

    marketing_before = _fingerprint(ticket_id, "marketing")
    approved = resume_approval(
        ticket_id,
        "operaciones",
        "approve",
        DEPARTMENTS["operaciones"].owner,
        database_url=_url(),
    )
    assert approved.phase == "approved"
    assert approved.approval_status == "approved"
    assert approved.interrupted is False
    marketing_after = _fingerprint(ticket_id, "marketing")
    assert marketing_after == marketing_before
    assert marketing_after["interrupted"] is True
    live = _snapshot(ticket_id, "marketing")
    assert live.interrupts
    assert live.interrupts[0].value["department_id"] == "marketing"
    assert live.interrupts[0].value["draft"] == "Original marketing draft."
    assert _section(ticket_id, "marketing")[0] is None
    assert _section(ticket_id, "operaciones")[0] == "approved"
    assert [row[0] for row in _decisions(ticket_id)] == ["operaciones"]
    assert _ticket(ticket_id)[0] == "waiting_for_approval"


def test_paused_department_resumes_from_a_new_process(engine) -> None:
    ticket_id = _seed("marketing")
    started = start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    assert started[0].interrupted is True
    owner = DEPARTMENTS["marketing"].owner
    script = f"""
import os
import sys
sys.path.insert(0, os.environ["RFP_REPO_ROOT"])
sys.path.insert(0, os.path.join(os.environ["RFP_REPO_ROOT"], "services", "api"))
from data.pipelines.rfp_approval.graph import resume_approval
pause = resume_approval(
    "{ticket_id}",
    "marketing",
    "approve",
    {owner!r},
    database_url=os.environ["DATABASE_URL"],
)
print(pause.phase)
print(pause.approval_status)
print(pause.interrupted)
"""
    env = os.environ.copy()
    env["RFP_REPO_ROOT"] = str(_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["approved", "approved", "False"]
    snap = _snapshot(ticket_id, "marketing")
    assert snap.interrupts == ()
    assert snap.values["phase"] == "approved"
    assert _section(ticket_id, "marketing")[0] == "approved"
    assert _ticket(ticket_id)[0] == "waiting_for_approval"


def test_start_rejects_a_ticket_that_is_still_drafting(engine) -> None:
    ticket_id = _seed("marketing", status="drafting")
    with pytest.raises(ApprovalGateError, match="cannot start approval"):
        start_approval(ticket_id, database_url=_url(), chat=_chat([]))
    assert _ticket(ticket_id)[0] == "drafting"
    snap = _snapshot(ticket_id, "marketing")
    assert snap.created_at is None
    assert snap.interrupts == ()
    assert _decisions(ticket_id) == []
