"""Classifier unit tests with deterministic model mocks (no live LLM)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.agents.classifier import (  # noqa: E402
    ClassifierSchemaError,
    ClassifierResult,
    classify_document,
)


def test_classifier_formal_accept() -> None:
    md = (
        "REQUEST FOR PROPOSAL (RFP)\n\nCo-Branded Food & Beverage Concession\n"
        "Issuing Organization: Sunset Bay Resorts, LLC\n"
        "Proposal Due Date: September 2, 2026\n"
        "Estimated annual contract value: $60,000–$75,000 USD\n"
    )

    def chat(*, system: str, user: str, **_kw):
        assert "Sunset Bay" in user
        return {
            "is_rfp": True,
            "confidence": 0.95,
            "reason": "Formal RFP with scope, deadline, and pricing.",
            "detected_departments": [
                "marketing",
                "operaciones",
                "procurement",
                "training",
            ],
        }

    result = classify_document(md, {"client_name": "Sunset Bay Resorts, LLC"}, chat=chat)
    assert result.is_rfp is True
    assert result.confidence == 0.95
    assert "training" in result.detected_departments


def test_classifier_informal_accept() -> None:
    md = (
        "Somos Andes Tech Solutions.\n"
        "Necesitamos catering semanal para alrededor de 220 personas en Medellín.\n"
        "menú estándar. Antes del 18 de agosto.\n"
    )

    def chat(*, system: str, user: str, **_kw):
        return {
            "is_rfp": True,
            "confidence": 0.82,
            "reason": "Informal catering request with volume and deadline.",
            "detected_departments": ["marketing", "operaciones", "procurement"],
        }

    result = classify_document(md, chat=chat)
    assert result.is_rfp is True
    assert "training" not in result.detected_departments


def test_classifier_invalid_reject() -> None:
    md = (
        "Asunto: Pregunta sobre franquicias Brasaland\n"
        "Vivo en Cali y soy fanático. Quería preguntar si manejan franquicias.\n"
    )

    def chat(*, system: str, user: str, **_kw):
        return {
            "is_rfp": False,
            "confidence": 0.91,
            "reason": "Franchise curiosity without commercial catering scope.",
            "detected_departments": [],
        }

    result = classify_document(md, chat=chat)
    assert result.is_rfp is False


def test_classifier_schema_violation() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {"is_rfp": "maybe", "confidence": 2.0, "reason": ""}

    with pytest.raises(ClassifierSchemaError):
        classify_document("some markdown body here", chat=chat)


def test_classifier_rejects_unknown_department() -> None:
    def chat(*, system: str, user: str, **_kw):
        return {
            "is_rfp": True,
            "confidence": 0.7,
            "reason": "ok",
            "detected_departments": ["warehouse"],
        }

    with pytest.raises(ClassifierSchemaError):
        classify_document("enough markdown text for a call", chat=chat)


def test_borderline_low_confidence_still_pass_schema() -> None:
    """Policy: low confidence + is_rfp true is valid; graph still routes to orch."""
    result = ClassifierResult.model_validate(
        {
            "is_rfp": True,
            "confidence": 0.31,
            "reason": "Weak but plausible catering ask",
            "detected_departments": ["operaciones"],
        }
    )
    assert result.is_rfp is True
    assert result.confidence < 0.5
