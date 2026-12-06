"""Synthesizer unit tests (mocked model)."""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.agents.synthesizer import (  # noqa: E402
    ROUTING_NEXT_PART2,
    SynthesizerSchemaError,
    routing_payload,
    synthesize,
)
from data.pipelines.rfp_intake.constants import suggested_contact_for  # noqa: E402


def test_synthesize_builds_sales_brief() -> None:
    workers = [
        {
            "department_id": "marketing",
            "key_aspects": ["Co-brand ask"],
            "open_questions": [],
            "suggested_contact_role": suggested_contact_for("marketing"),
        },
        {
            "department_id": "operaciones",
            "key_aspects": ["3 resorts"],
            "open_questions": ["Peak covers unknown"],
            "suggested_contact_role": suggested_contact_for("operaciones"),
        },
    ]

    def chat(*, system: str, user: str, **_kw):
        return {
            "summary": "RFP from Sunset Bay — due September 2, 2026",
            "by_department": [
                {
                    "department": "marketing",
                    "needs": ["Confirm co-brand terms"],
                    "contact": suggested_contact_for("marketing"),
                },
                {
                    "department": "operaciones",
                    "needs": ["Clarify peak covers"],
                    "contact": suggested_contact_for("operaciones"),
                },
            ],
            "readability_estimate": "moderate complexity",
            "routing_next": ROUTING_NEXT_PART2,
        }

    result = synthesize(
        metadata={"client_name": "Sunset Bay Resorts, LLC"},
        worker_results=workers,
        chat=chat,
    )
    assert "Sunset Bay" in result.summary
    assert result.routing_next == ROUTING_NEXT_PART2
    assert len(result.by_department) == 2


def test_routing_payload_includes_ticket_id() -> None:
    from data.pipelines.rfp_intake.agents.synthesizer import SynthesizerResult

    tid = uuid4()
    result = SynthesizerResult.model_validate(
        {
            "summary": "ok",
            "by_department": [
                {
                    "department": "marketing",
                    "needs": ["a"],
                    "contact": suggested_contact_for("marketing"),
                }
            ],
            "readability_estimate": "low",
            "routing_next": ROUTING_NEXT_PART2,
        }
    )
    payload = routing_payload(
        ticket_id=tid,
        result=result,
        departments_needed=["marketing"],
        worker_failures=[{"department_id": "training", "error": "boom"}],
        contradictions=[{"trigger": "cross_worker_money_mismatch"}],
    )
    assert payload["ticket_id"] == str(tid)
    assert payload["part1_status"] == "intake_complete"
    assert payload["routing_next"] == ROUTING_NEXT_PART2
    assert payload["worker_failures"][0]["department_id"] == "training"
    assert payload["contradictions"][0]["trigger"] == "cross_worker_money_mismatch"


def test_synthesizer_schema_violation() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {"summary": "only"}

    with pytest.raises(SynthesizerSchemaError):
        synthesize(
            metadata={},
            worker_results=[
                {
                    "department_id": "marketing",
                    "key_aspects": [],
                    "open_questions": [],
                    "suggested_contact_role": suggested_contact_for("marketing"),
                }
            ],
            chat=chat,
        )
