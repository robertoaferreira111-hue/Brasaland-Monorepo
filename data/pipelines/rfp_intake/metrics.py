"""Readability metrics via py-readability-metrics on Markdown body text.

Stored keys when individually computable:
- flesch_kincaid_grade
- flesch_kincaid_score
- flesch_reading_ease
- gunning_fog_score
- gunning_fog_grade_level
- smog_score
- coleman_liau_score
- ari_score

When nothing can be scored (text too short / all scorers fail), the result is
``{"computable": false, "reason": "..."}`` with no invented numbers.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from readability import Readability
from readability.exceptions import ReadabilityException

_MD_NOISE = re.compile(r"[#>*`\[\]|]+")


def _ensure_nltk() -> None:
    import nltk

    try:
        nltk.data.find("tokenizers/punkt_tab/english/")
    except LookupError:
        nltk.download("punkt_tab", quiet=True)
        nltk.download("punkt", quiet=True)


def _plain_text(markdown_body: str) -> str:
    text = _MD_NOISE.sub(" ", markdown_body or "")
    return re.sub(r"\s+", " ", text).strip()


def _grade_value(raw: object) -> float | str:
    text = str(raw)
    try:
        return float(text)
    except ValueError:
        return text


def compute_readability_scores(
    markdown_body: str,
    *,
    plain_text: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Return available readability scores or an explicit not-computable payload.

    The default preparer is the Part 1 one. Part 2 passes its own so headings
    and list items become sentence boundaries. Omitting ``plain_text`` keeps
    the Part 1 scores unchanged.
    """
    text = (plain_text or _plain_text)(markdown_body)
    word_count = len(text.split())
    if word_count < 100:
        return {
            "computable": False,
            "reason": "text_too_short",
            "word_count": word_count,
        }

    _ensure_nltk()
    try:
        reader = Readability(text)
    except Exception as exc:  # noqa: BLE001
        return {
            "computable": False,
            "reason": "not_computable",
            "detail": f"{type(exc).__name__}: {exc}",
        }

    scores: dict[str, Any] = {"computable": False, "word_count": word_count}
    failures: dict[str, str] = {}

    def _try(label: str, fn: Callable[[], Any], mapping: dict[str, Callable[[Any], Any]]) -> None:
        try:
            result = fn()
        except ReadabilityException as exc:
            failures[label] = str(exc)
            return
        except Exception as exc:  # noqa: BLE001
            failures[label] = f"{type(exc).__name__}: {exc}"
            return
        for key, getter in mapping.items():
            scores[key] = getter(result)

    _try(
        "flesch_kincaid",
        reader.flesch_kincaid,
        {
            "flesch_kincaid_grade": lambda r: _grade_value(r.grade_level),
            "flesch_kincaid_score": lambda r: float(r.score),
        },
    )
    _try(
        "flesch",
        reader.flesch,
        {"flesch_reading_ease": lambda r: float(r.score)},
    )
    _try(
        "gunning_fog",
        reader.gunning_fog,
        {
            "gunning_fog_score": lambda r: float(r.score),
            "gunning_fog_grade_level": lambda r: str(r.grade_level),
        },
    )
    _try("smog", reader.smog, {"smog_score": lambda r: float(r.score)})
    _try(
        "coleman_liau",
        reader.coleman_liau,
        {"coleman_liau_score": lambda r: float(r.score)},
    )
    _try("ari", reader.ari, {"ari_score": lambda r: float(r.score)})

    metric_keys = [
        "flesch_kincaid_grade",
        "flesch_kincaid_score",
        "flesch_reading_ease",
        "gunning_fog_score",
        "gunning_fog_grade_level",
        "smog_score",
        "coleman_liau_score",
        "ari_score",
    ]
    if any(key in scores for key in metric_keys):
        scores["computable"] = True
    else:
        scores = {
            "computable": False,
            "reason": "not_computable",
            "word_count": word_count,
            "detail": failures or "no scorers succeeded",
        }
        return scores

    if failures:
        scores["partial_failures"] = failures
    return scores
