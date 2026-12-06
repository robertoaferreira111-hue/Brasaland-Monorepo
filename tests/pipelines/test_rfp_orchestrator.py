"""Orchestrator unit tests: provenance, invalid department, schema violation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.agents.orchestrator import (  # noqa: E402
    OrchestratorSchemaError,
    disagreement_notes,
    orchestrate,
)


_FORMAL_MD = """
REQUEST FOR PROPOSAL (RFP)

Co-Branded Food & Beverage Concession Partnership

Issuing Organization: Sunset Bay Resorts, LLC
Location: Florida resort properties
Proposal Due Date: September 2, 2026
Estimated annual contract value: $60,000–$75,000 USD

Scope: operate a branded concession stand in each of the 3 resort properties
and create a co-branded signature menu item exclusive to Sunset Bay Resorts.
""".strip()


_INFORMAL_MD = """
Somos Andes Tech Solutions — Medellín, Colombia

Necesitamos catering semanal para alrededor de 220 personas.
Usando el menú estándar que ya manejan.
Contrato por un año. Antes del 18 de agosto.
""".strip()


def test_orchestrator_formal_all_four_departments() -> None:
    def chat(*, system: str, user: str, **_kw):
        excerpt = "operate a branded concession stand in each of the 3 resort properties"
        return {
            "workstreams": [
                {
                    "department_id": "marketing",
                    "section_refs": ["Co-branding"],
                    "prompt_context": excerpt,
                },
                {
                    "department_id": "operaciones",
                    "section_refs": ["Concession setup"],
                    "prompt_context": excerpt,
                },
                {
                    "department_id": "procurement",
                    "section_refs": ["Volume"],
                    "prompt_context": excerpt,
                },
                {
                    "department_id": "training",
                    "section_refs": ["Signature menu"],
                    "prompt_context": "co-branded signature menu item exclusive to Sunset Bay Resorts",
                },
            ]
        }

    result = orchestrate(_FORMAL_MD, chat=chat)
    assert {ws.department_id for ws in result.workstreams} == {
        "marketing",
        "operaciones",
        "procurement",
        "training",
    }


def test_orchestrator_informal_omits_training() -> None:
    """Standard menu → no training (BRIEFING seed expectation)."""

    def chat(*, system: str, user: str, **_kw):
        excerpt = "Usando el menú estándar que ya manejan."
        return {
            "workstreams": [
                {
                    "department_id": "marketing",
                    "section_refs": ["Client"],
                    "prompt_context": excerpt,
                },
                {
                    "department_id": "operaciones",
                    "section_refs": ["Volume"],
                    "prompt_context": "alrededor de 220 personas",
                },
                {
                    "department_id": "procurement",
                    "section_refs": ["Menu"],
                    "prompt_context": excerpt,
                },
            ]
        }

    result = orchestrate(_INFORMAL_MD, chat=chat)
    ids = {ws.department_id for ws in result.workstreams}
    assert ids == {"marketing", "operaciones", "procurement"}
    assert "training" not in ids


def test_orchestrator_rejects_invented_prompt_context() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {
            "workstreams": [
                {
                    "department_id": "operaciones",
                    "section_refs": ["Made up"],
                    "prompt_context": "This sentence does not appear in the document at all.",
                }
            ]
        }

    with pytest.raises(OrchestratorSchemaError, match="substring"):
        orchestrate(_FORMAL_MD, chat=chat)


def test_orchestrator_invalid_department_id() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {
            "workstreams": [
                {
                    "department_id": "warehouse",
                    "section_refs": ["x"],
                    "prompt_context": "Sunset Bay Resorts, LLC",
                }
            ]
        }

    with pytest.raises(OrchestratorSchemaError):
        orchestrate(_FORMAL_MD, chat=chat)


def test_orchestrator_schema_violation_empty_workstreams() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {"workstreams": []}

    with pytest.raises(OrchestratorSchemaError):
        orchestrate(_FORMAL_MD, chat=chat)


def test_disagreement_notes_record_only_in_sets() -> None:
    notes = disagreement_notes(
        ["marketing", "training"],
        ["marketing", "operaciones", "procurement"],
    )
    assert notes["only_in_classifier_hint"] == ["training"]
    assert notes["only_in_orchestrator"] == ["operaciones", "procurement"]
    assert "orchestrator is authoritative" in notes["policy"]
