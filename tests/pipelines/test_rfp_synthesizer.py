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
from data.pipelines.rfp_intake.constants import (  # noqa: E402
    CLASSIFIER_BORDERLINE_CONFIDENCE,
    suggested_contact_for,
)


def test_synthesize_builds_marketing_brief() -> None:
    workers = [
        {
            "department_id": "marketing",
            "key_aspects": ["Co-brand ask"],
            "open_questions": ["Exclusivity term length?"],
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
        assert "Marketing-facing" in system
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
        metadata={
            "client_name": "Sunset Bay Resorts, LLC",
            "classifier_confidence": 0.95,
        },
        worker_results=workers,
        contradictions=[{"trigger": "cross_worker_money_mismatch"}],
        chat=chat,
    )
    assert "Sunset Bay" in result.summary
    assert result.routing_next == ROUTING_NEXT_PART2
    assert len(result.by_department) == 2
    assert result.contradictions[0]["trigger"] == "cross_worker_money_mismatch"
    assert result.low_classifier_confidence is False
    marketing = next(r for r in result.by_department if r.department == "marketing")
    assert "Exclusivity" in marketing.open_questions[0]


def test_routing_payload_includes_ticket_id_and_flags() -> None:
    from data.pipelines.rfp_intake.agents.synthesizer import SynthesizerResult

    tid = uuid4()
    result = SynthesizerResult.model_validate(
        {
            "summary": "ok",
            "by_department": [
                {
                    "department": "marketing",
                    "needs": ["a"],
                    "open_questions": ["b"],
                    "contact": suggested_contact_for("marketing"),
                }
            ],
            "readability_estimate": "low",
            "routing_next": ROUTING_NEXT_PART2,
            "contradictions": [],
            "low_classifier_confidence": True,
        }
    )
    payload = routing_payload(
        ticket_id=tid,
        result=result,
        departments_needed=["marketing"],
        classifier_confidence=0.4,
        contradictions=[{"trigger": "cross_worker_money_mismatch"}],
    )
    assert payload["ticket_id"] == str(tid)
    assert payload["part1_status"] == "intake_complete"
    assert payload["routing_next"] == ROUTING_NEXT_PART2
    assert payload["low_classifier_confidence"] is True
    assert payload["classifier_borderline_threshold"] == CLASSIFIER_BORDERLINE_CONFIDENCE
    assert payload["contradictions"][0]["trigger"] == "cross_worker_money_mismatch"
    assert "worker_failures" not in payload


def test_low_confidence_flag_when_below_borderline() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {
            "summary": "brief",
            "by_department": [
                {
                    "department": "marketing",
                    "needs": ["n"],
                    "contact": suggested_contact_for("marketing"),
                }
            ],
            "readability_estimate": "low",
            "routing_next": ROUTING_NEXT_PART2,
        }

    result = synthesize(
        metadata={"classifier_confidence": CLASSIFIER_BORDERLINE_CONFIDENCE - 0.1},
        worker_results=[
            {
                "department_id": "marketing",
                "key_aspects": ["x"],
                "open_questions": [],
                "suggested_contact_role": suggested_contact_for("marketing"),
            }
        ],
        chat=chat,
    )
    assert result.low_classifier_confidence is True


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
