"""Part 2 limits. Evaluators are not implemented; this module only reads policy.

Environment variables (all optional):

- ``RFP_RESPONSE_MAX_ITERATIONS`` — default 3, must be an integer >= 1
- ``RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE`` — default 12
- ``RFP_RESPONSE_MAX_GUNNING_FOG`` — default 14
- ``RFP_FX_COP_PER_USD`` — optional reference COP per 1 USD. Unset means no conversion.

A source scored by Part 1 with ``reason == "text_too_short"`` (under 100 words)
is not a readability failure. The reason is copied into ``details``. Other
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
    return _env_int(_MAX_ITERATIONS, 3, minimum=1)


def max_flesch_kincaid_grade() -> float:
    return _env_float(_MAX_FLESCH, 12.0)


def max_gunning_fog() -> float:
    return _env_float(_MAX_FOG, 14.0)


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
    """Map a Part 1 readability payload to pass/fail without calling a model."""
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
        },
    )
