"""Unit tests for RFP PDF→Markdown conversion and readability metrics."""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.convert import (  # noqa: E402
    ConversionError,
    convert_pdf_to_markdown,
)
from data.pipelines.rfp_intake.metrics import compute_readability_scores  # noqa: E402
from data.pipelines.rfp_intake.metadata import (  # noqa: E402
    extract_metadata,
    extract_metadata_deterministic,
)

_SEEDS = _ROOT / "rfp-requests" / "brasaland"


@pytest.fixture(scope="module")
def seed_markdown() -> dict[str, str]:
    from markitdown import MarkItDown

    converter = MarkItDown()
    out: dict[str, str] = {}
    for path in sorted(_SEEDS.glob("brasaland-request-*.pdf")):
        out[path.name] = converter.convert(str(path)).text_content or ""
    return out


def test_convert_writes_markdown_for_formal_rfp(tmp_path: Path) -> None:
    pdf = _SEEDS / "brasaland-request-1.pdf"
    target = tmp_path / "out.md"
    convert_pdf_to_markdown(pdf, target)
    text = target.read_text(encoding="utf-8")
    assert "Sunset Bay Resorts" in text
    assert len(text) > 40


def test_convert_empty_output_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _Empty:
        text_content = "   "

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.convert.MarkItDown",
        lambda: type("MD", (), {"convert": lambda self, path: _Empty()})(),
    )
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    with pytest.raises(ConversionError, match="empty or unreadable"):
        convert_pdf_to_markdown(pdf, tmp_path / "empty.md")


def test_metrics_short_text_not_computable() -> None:
    scores = compute_readability_scores("Too short.")
    assert scores["computable"] is False
    assert scores["reason"] == "text_too_short"


def test_metrics_include_flesch_kincaid_and_gunning_fog(seed_markdown: dict[str, str]) -> None:
    scores = compute_readability_scores(seed_markdown["brasaland-request-1.pdf"])
    assert scores["computable"] is True
    assert "flesch_kincaid_score" in scores
    assert "gunning_fog_score" in scores


def test_metadata_formal_rfp(seed_markdown: dict[str, str]) -> None:
    result = extract_metadata_deterministic(seed_markdown["brasaland-request-1.pdf"])
    assert result.client_name and "Sunset Bay" in result.client_name
    assert result.location == "Florida"
    assert result.deadline is not None
    assert result.budget_range is not None
    assert "$60" in result.budget_range
    assert result.missing_fields == []


def test_metadata_informal_rfp_no_invented_budget(seed_markdown: dict[str, str]) -> None:
    result = extract_metadata_deterministic(seed_markdown["brasaland-request-2.pdf"])
    assert result.client_name == "Andes Tech Solutions"
    assert result.location == "Medellín"
    assert result.service_type == "weekly catering"
    assert result.budget_range is None
    assert "budget_range" in result.missing_fields
    assert result.deadline is not None


def test_metadata_invalid_document_mostly_null(seed_markdown: dict[str, str]) -> None:
    result = extract_metadata_deterministic(seed_markdown["brasaland-request-3.pdf"])
    assert result.client_name is None
    assert result.service_type is None
    assert result.scope is None
    assert result.deadline is None
    assert result.budget_range is None
    assert "deadline" in result.missing_fields


def test_metadata_llm_fill_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    body = "We need catering next month in Miami for our team."

    def _fake(_markdown: str) -> dict[str, str | None]:
        return {
            "client_name": "Acme",
            "location": "Miami",
            "service_type": "catering",
            "scope": None,
            "deadline": None,
            "budget_range": None,
        }

    monkeypatch.setattr(
        "data.pipelines.rfp_intake.metadata._generation_configured",
        lambda: True,
    )
    monkeypatch.setattr(
        "data.pipelines.rfp_intake.metadata._llm_complete",
        _fake,
    )
    result = extract_metadata(body, use_llm=True)
    assert result.extraction_method == "hybrid"
    assert result.client_name == "Acme"
    assert result.location == "Miami"
    assert result.budget_range is None
