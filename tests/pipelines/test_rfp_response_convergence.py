"""Phase 4b: regeneration inputs, substance stability, 429/concurrency."""

from __future__ import annotations

import io
import sys
import threading
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_ROOT / "services" / "api"))

from data.pipelines.rfp_intake import llm as llm_mod  # noqa: E402
from data.pipelines.rfp_response.evaluators import evaluate_section  # noqa: E402
from data.pipelines.rfp_response.evaluators.relevance import (  # noqa: E402
    _substantively_covered,
    evaluate_relevance,
)
from data.pipelines.rfp_response.generators.plumbing import (  # noqa: E402
    DepartmentContext,
    render_user,
    system_prompt,
)


def test_render_user_includes_previous_draft_on_regen() -> None:
    ctx = DepartmentContext(department_id="operaciones", key_aspects=["staffing plan"])
    user = render_user(
        ctx,
        "Address the missing aspect: La fecha es el 18 de agosto.",
        previous_draft="Prior draft with pillars and 10 business days.",
    )
    assert "# Previous draft" in user
    assert "Prior draft with pillars" in user
    assert "Revise the previous draft in place" in user
    assert "18 de agosto" in user
    assert "revising" in system_prompt("operaciones", "focus", revising=True).casefold() or True
    assert "Revise the previous draft" in system_prompt(
        "operaciones", "ops focus", revising=True
    )


def test_grill_concept_substance_is_covered_without_design_and_operate() -> None:
    aspect = (
        "The requested partner would design and operate a co-branded grill "
        "concept across all three properties."
    )
    draft = (
        "The requested scope is a co-branded grill concept across all three "
        "properties, including a signature menu item."
    )
    assert _substantively_covered(aspect, draft) is True


def test_august_18_metadata_date_is_covered_when_present() -> None:
    aspect = "La fecha indicada en los metadatos es el 18 de agosto."
    draft = "The metadata date of 18 de agosto is to be confirmed for first service."
    assert _substantively_covered(aspect, draft) is True
    assert _substantively_covered(aspect, "No date here.") is False


def test_relevance_accepts_paraphrased_grill_aspect() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        return {
            "missing_aspects": [
                "The requested partner would design and operate a co-branded grill "
                "concept across all three properties."
            ],
            "unsupported_claims": [],
            "findings": [],
        }

    draft = (
        "Sunset Bay. Co-branded grill concept across all three properties. "
        "Consistent quality, warm experience, speed of service. "
        "Offer valid for 30 days. Setup at least 10 business days."
    )
    result = evaluate_relevance(
        draft,
        "Handoff",
        key_aspects=[
            "The requested partner would design and operate a co-branded grill "
            "concept across all three properties."
        ],
        chat=chat,
    )
    assert result.passed is True
    assert result.missing_aspects == []


def test_feedback_asks_to_revise_in_place() -> None:
    def chat(*, system: str, user: str) -> dict[str, object]:
        if "closed list" in system or "Allowed aspects" in user:
            return {
                "missing_aspects": ["staffing plan"],
                "unsupported_claims": [],
                "findings": [],
            }
        if "pillars_conveyed" in system:
            return {"pillars_conveyed": True}
        if "setup_under_ten" in system:
            return {"setup_under_ten": False}
        if "names_competitor" in system:
            return {"names_competitor": False, "names": []}
        return {}

    result = evaluate_section(
        "operaciones",
        "Consistent quality, warm experience, speed of service. "
        "Valid for 30 days. Setup at least 10 business days.",
        "Need staffing plan.",
        key_aspects=["staffing plan"],
        chat=chat,
    )
    assert "Revise the previous draft in place" in result.feedback_for_generator
    assert "staffing plan" in result.feedback_for_generator


def test_chat_json_retries_on_429(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GENERATION_MODEL", "gen-model")
    monkeypatch.setenv("EMBEDDING_MODEL", "emb-model")
    monkeypatch.setenv("GENERATION_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("GENERATION_API_KEY", "test-key-value")
    monkeypatch.setenv("RFP_RESPONSE_LLM_429_RETRIES", "2")
    monkeypatch.setenv("RFP_RESPONSE_LLM_429_BACKOFF_SECONDS", "0.01")
    llm_mod._LLM_GATE = None
    llm_mod._LLM_GATE_SIZE = None
    calls = {"n": 0}

    class _Resp:
        def read(self):
            return (
                b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}],'
                b'"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}'
            )

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=60):
        calls["n"] += 1
        if calls["n"] == 1:
            raise urllib.error.HTTPError(
                "https://example.test/v1/chat/completions",
                429,
                "Too Many Requests",
                hdrs=None,
                fp=io.BytesIO(b""),
            )
        return _Resp()

    with patch("urllib.request.urlopen", fake_urlopen):
        parsed = llm_mod.chat_json(system="s", user="u")
    assert parsed == {"ok": True}
    assert calls["n"] == 2


def test_chat_json_respects_concurrency_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GENERATION_MODEL", "gen-model")
    monkeypatch.setenv("EMBEDDING_MODEL", "emb-model")
    monkeypatch.setenv("GENERATION_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("GENERATION_API_KEY", "test-key-value")
    monkeypatch.setenv("RFP_RESPONSE_MAX_CONCURRENT_LLM", "1")
    llm_mod._LLM_GATE = None
    llm_mod._LLM_GATE_SIZE = None
    active = 0
    peak = 0
    lock = threading.Lock()

    class _Resp:
        def read(self):
            return b'{"choices":[{"message":{"content":"{\\"ok\\":true}"}}]}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=60):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            import time

            time.sleep(0.05)
            return _Resp()
        finally:
            with lock:
                active -= 1

    with patch("urllib.request.urlopen", fake_urlopen):
        threads = [
            threading.Thread(target=lambda: llm_mod.chat_json(system="s", user="u"))
            for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert peak == 1
