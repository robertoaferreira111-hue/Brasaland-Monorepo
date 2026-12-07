"""LLM JSON parsing edge cases (no network)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake import llm as llm_mod  # noqa: E402


def test_chat_json_accepts_literal_newline_inside_string(
    monkeypatch,
) -> None:
    """Models sometimes emit raw newlines in JSON strings; strict=False keeps parse."""
    monkeypatch.setenv("GENERATION_MODEL", "test-model")
    monkeypatch.setenv("EMBEDDING_MODEL", "other-model")
    monkeypatch.setenv("GENERATION_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("GENERATION_API_KEY", "dummy")
    llm_mod.clear_usage_log()

    # Valid JSON object with a literal newline inside a string value.
    content = '{"ok": true, "reason": "line1\nline2"}'
    payload = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
    }
    fake_resp = MagicMock()
    fake_resp.read.return_value = json.dumps(payload).encode()
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.__exit__.return_value = False

    with patch("urllib.request.urlopen", return_value=fake_resp):
        parsed = llm_mod.chat_json(system="s", user="u")
    assert parsed["ok"] is True
    assert "line1" in parsed["reason"] and "line2" in parsed["reason"]
    assert llm_mod.usage_log()[0]["total_tokens"] == 3


def test_chat_json_still_rejects_structurally_invalid_json(monkeypatch) -> None:
    monkeypatch.setenv("GENERATION_MODEL", "test-model")
    monkeypatch.setenv("EMBEDDING_MODEL", "other-model")
    monkeypatch.setenv("GENERATION_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("GENERATION_API_KEY", "dummy")

    payload = {"choices": [{"message": {"content": "{not-json"}}]}
    fake_resp = MagicMock()
    fake_resp.read.return_value = json.dumps(payload).encode()
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.__exit__.return_value = False

    with patch("urllib.request.urlopen", return_value=fake_resp):
        try:
            llm_mod.chat_json(system="s", user="u")
            raised = False
        except llm_mod.LlmResponseError:
            raised = True
    assert raised
