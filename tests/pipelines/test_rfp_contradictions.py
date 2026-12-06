"""Cross-worker contradiction surfacing (Part 1 surfaces only)."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from data.pipelines.rfp_intake.contradictions import (  # noqa: E402
    find_worker_contradictions,
)


def test_money_mismatch_across_departments() -> None:
    rows = [
        {
            "department_id": "marketing",
            "key_aspects": ["Budget noted as $50,000 USD"],
            "open_questions": [],
        },
        {
            "department_id": "procurement",
            "key_aspects": ["Client range $80,000–$100,000"],
            "open_questions": [],
        },
    ]
    found = find_worker_contradictions(rows)
    assert any(row["trigger"] == "cross_worker_money_mismatch" for row in found)
    assert all(row["resolution"] == "surface_only" for row in found)


def test_matching_money_is_not_a_contradiction() -> None:
    rows = [
        {
            "department_id": "marketing",
            "key_aspects": ["Budget $50,000"],
            "open_questions": [],
        },
        {
            "department_id": "procurement",
            "key_aspects": ["Same $50,000 envelope"],
            "open_questions": [],
        },
    ]
    assert find_worker_contradictions(rows) == []


def test_headcount_mismatch() -> None:
    rows = [
        {
            "department_id": "operaciones",
            "key_aspects": ["About 220 people per shift"],
            "open_questions": [],
        },
        {
            "department_id": "training",
            "key_aspects": ["Train 80 staff"],
            "open_questions": [],
        },
    ]
    found = find_worker_contradictions(rows)
    assert any(row["trigger"] == "cross_worker_headcount_mismatch" for row in found)
