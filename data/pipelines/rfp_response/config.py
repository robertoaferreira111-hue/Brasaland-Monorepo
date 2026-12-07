"""Part 2 limits and readability policy.

Environment variables (all optional):

- ``RFP_RESPONSE_MAX_ITERATIONS`` — default 3, must be an integer >= 1.
  ``iterations`` equals the number of failed evaluations. With a limit of 3
  there are at most 3 evaluations and 2 regenerations. A first-pass success
  stores ``iterations = 0``. Infrastructure errors are retried once and do
  not consume an iteration.
- ``RFP_RESPONSE_MAX_CONCURRENT_LLM`` — default 4. Caps concurrent
  generation/evaluator model calls for a process so a full ticket run does
  not trip provider rate limits.
- ``RFP_RESPONSE_LLM_429_RETRIES`` — default 3. Extra bounded waits inside
  ``chat_json`` on HTTP 429 before the call fails (separate from the loop's
  one infrastructure retry).
- ``RFP_RESPONSE_LLM_429_BACKOFF_SECONDS`` — default 2. Base backoff; waits
  are base, 2×base, 4×base, …
- ``RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE`` — default 14
- ``RFP_RESPONSE_MAX_GUNNING_FOG`` — default 17
- ``RFP_FX_COP_PER_USD`` — optional reference COP per 1 USD. Unset means no conversion.
- ``RFP_RESPONSE_COMPETITOR_NAMES`` — optional comma-separated competitor names.
  Empty by default. Brasaland and the client are never treated as competitors.

The Flesch-Kincaid and Gunning fog defaults are 14 and 17 because real
Phase 2c proposal drafts of this kind score about 10–13 Flesch-Kincaid and
12–16 Gunning fog. The old 12/14 pair failed those drafts.

A source scored with ``reason == "text_too_short"`` (under 100 words) is not
a readability failure. The reason is copied into ``details``. Other
non-computable payloads do not pass, because the text was long enough to score
and no grade was produced.
"""

from __future__ import annotations

import os
from typing import Any

from data.pipelines.rfp_response.models import ReadabilityResult

_MAX_ITERATIONS = "RFP_RESPONSE_MAX_ITERATIONS"
_MAX_FLESCH = "RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE"
_MAX_FOG = "RFP_RESPONSE_MAX_GUNNING_FOG"
_COMPETITORS = "RFP_RESPONSE_COMPETITOR_NAMES"


def _env_int(name: str, default: int, *, minimum: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if value < 0:
        raise ValueError(f"{name} must be >= 0")
    return value


def max_iterations() -> int:
    """Hard cap on failed evaluations per department (README loop semantics)."""
    return _env_int(_MAX_ITERATIONS, 3, minimum=1)


def max_concurrent_llm() -> int:
    """Process-wide cap on concurrent chat/completions calls."""
    from data.pipelines.rfp_intake.llm import max_concurrent_llm as _impl

    return _impl()


def llm_429_retries() -> int:
    """Extra HTTP 429 attempts inside ``chat_json`` (not loop iterations)."""
    from data.pipelines.rfp_intake.llm import llm_429_retries as _impl

    return _impl()


def llm_429_backoff_seconds() -> float:
    from data.pipelines.rfp_intake.llm import llm_429_backoff_seconds as _impl

    return _impl()


def max_flesch_kincaid_grade() -> float:
    return _env_float(_MAX_FLESCH, 14.0)


def max_gunning_fog() -> float:
    return _env_float(_MAX_FOG, 17.0)


def competitor_names() -> list[str]:
    """Optional competitor names from ``RFP_RESPONSE_COMPETITOR_NAMES``. Empty default."""
    raw = os.getenv(_COMPETITORS)
    if raw is None or raw.strip() == "":
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def reference_fx_cop_per_usd() -> float | None:
    """COP per 1 USD used only to label a conversion of a figure the RFP already states.

    Unset means generators must not invent the other currency.
    """
    raw = os.getenv("RFP_FX_COP_PER_USD")
    if raw is None or raw.strip() == "":
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("RFP_FX_COP_PER_USD must be a number") from exc
    if value <= 0:
        raise ValueError("RFP_FX_COP_PER_USD must be > 0")
    return value


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def interpret_readability(scores: dict[str, Any] | None) -> ReadabilityResult:
    """Map a readability payload to pass/fail without calling a model."""
    payload = dict(scores or {})
    reason = payload.get("reason")
    word_count = payload.get("word_count")
    short = reason == "text_too_short" or (
        payload.get("computable") is False
        and isinstance(word_count, int)
        and word_count < 100
    )
    if short:
        return ReadabilityResult(
            passed=True,
            score=None,
            details={
                "computable": False,
                "reason": "text_too_short",
                "word_count": word_count,
                "non_failing": True,
            },
        )

    fk = _as_float(payload.get("flesch_kincaid_grade"))
    fog = _as_float(payload.get("gunning_fog_score"))
    fk_limit = max_flesch_kincaid_grade()
    fog_limit = max_gunning_fog()
    missing: list[str] = []
    if fk is None:
        missing.append("flesch_kincaid_grade")
    if fog is None:
        missing.append("gunning_fog_score")
    failures: list[str] = []
    if fk is not None and fk > fk_limit:
        failures.append("flesch_kincaid_grade")
    if fog is not None and fog > fog_limit:
        failures.append("gunning_fog_score")
    passed = not missing and not failures
    return ReadabilityResult(
        passed=passed,
        score=fk,
        details={
            "computable": bool(payload.get("computable")),
            "flesch_kincaid_grade": fk,
            "gunning_fog_score": fog,
            "max_flesch_kincaid_grade": fk_limit,
            "max_gunning_fog": fog_limit,
            "missing_metrics": missing,
            "over_threshold": failures,
            "reason": reason,
            "word_count": word_count,
        },
    )
