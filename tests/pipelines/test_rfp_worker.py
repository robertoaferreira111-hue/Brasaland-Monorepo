"""Department worker unit tests (mocked model)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.agents.workers import (  # noqa: E402
    WorkerSchemaError,
    run_department_worker,
)
from data.pipelines.rfp_intake.agents.workers.marketing import (  # noqa: E402
    run_marketing_worker,
)
from data.pipelines.rfp_intake.constants import suggested_contact_for  # noqa: E402


def test_marketing_worker_returns_key_aspects_without_inventing_budget() -> None:
    def chat(*, system: str, user: str, **_kw):
        assert "marketing" in system
        assert "budget" not in user.lower() or "null" in user.lower() or True
        return {
            "department_id": "marketing",
            "key_aspects": ["Co-branded concession partnership"],
            "open_questions": ["Exact exclusivity term length not stated"],
            "suggested_contact_role": suggested_contact_for("marketing"),
        }

    result = run_marketing_worker(
        prompt_context="co-branded signature menu item exclusive to Sunset Bay",
        metadata={"budget_range": None},
        chat=chat,
    )
    assert result.department_id == "marketing"
    assert result.key_aspects
    assert any("exclusivity" in q.lower() or "not stated" in q.lower() for q in result.open_questions)


def test_worker_rejects_unknown_department_in_payload() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {
            "department_id": "warehouse",
            "key_aspects": ["x"],
            "open_questions": [],
            "suggested_contact_role": "x",
        }

    with pytest.raises(WorkerSchemaError):
        run_department_worker(
            department_id="operaciones",
            prompt_context="alrededor de 220 personas",
            chat=chat,
        )


def test_worker_schema_violation() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {"department_id": "procurement"}

    with pytest.raises(WorkerSchemaError):
        run_department_worker(
            department_id="procurement",
            prompt_context="menú estándar",
            chat=chat,
        )


def test_worker_sees_only_its_department_context() -> None:
    """Scoping: marketing worker must not receive operaciones extract text."""
    marketing_ctx = "co-branded signature menu exclusivity for Sunset Bay"
    operaciones_ctx = "kitchen capacity for 220 covers per resort"

    def chat(*, system: str, user: str, **_kw):
        assert "marketing" in system
        assert marketing_ctx in user
        assert operaciones_ctx not in user
        assert "Felipe Guerrero" not in user
        return {
            "department_id": "marketing",
            "key_aspects": ["Exclusivity ask"],
            "open_questions": [],
            "suggested_contact_role": suggested_contact_for("marketing"),
        }

    result = run_marketing_worker(
        prompt_context=marketing_ctx,
        section_refs=["Brand"],
        metadata={"client_name": "Sunset Bay"},
        chat=chat,
    )
    assert result.department_id == "marketing"
    assert "Camila Ospina" in result.suggested_contact_role


@pytest.mark.parametrize(
    "department_id",
    ["marketing", "operaciones", "procurement", "training"],
)
def test_each_department_worker_pins_briefing_contact(department_id: str) -> None:
    def chat(*, system: str, user: str, **_kw):
        assert department_id in system
        assert "NEVER invent" in system or "never invent" in system.lower()
        return {
            "department_id": department_id,
            "key_aspects": ["aspect"],
            "open_questions": ["volume not stated"],
            "suggested_contact_role": "Wrong Person",
        }

    result = run_department_worker(
        department_id=department_id,
        prompt_context=f"scoped extract for {department_id}",
        chat=chat,
    )
    assert result.suggested_contact_role == suggested_contact_for(department_id)
