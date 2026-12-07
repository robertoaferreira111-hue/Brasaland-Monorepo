"""Surface cross-worker contradictions in structured state (Part 1).

Does not resolve conflicts — Part 3 arbitration owns resolution. Part 1 only
records detectable disagreements for Sales / later stages.
"""

from __future__ import annotations

import re
from typing import Any

_MONEY = re.compile(
    r"\$\s*([\d,]+(?:\.\d+)?)\s*(?:–|-|to)?\s*\$?\s*([\d,]+(?:\.\d+)?)?\s*(USD|usd)?",
    re.I,
)
_HEADCOUNT = re.compile(
    r"\b(\d{2,4})\s*(?:personas|people|employees|covers|guests|staff)\b",
    re.I,
)


def _norm_money(match: re.Match[str]) -> str:
    low = match.group(1).replace(",", "")
    high = (match.group(2) or low).replace(",", "")
    return f"${low}-{high}"


def find_worker_contradictions(
    worker_results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return structured contradiction records across department worker outputs."""
    money_by_dept: dict[str, set[str]] = {}
    heads_by_dept: dict[str, set[str]] = {}
    for row in worker_results:
        dept = str(row.get("department_id") or "")
        blob = " ".join(
            list(row.get("key_aspects") or []) + list(row.get("open_questions") or [])
        )
        money_by_dept.setdefault(dept, set())
        heads_by_dept.setdefault(dept, set())
        for match in _MONEY.finditer(blob):
            money_by_dept[dept].add(_norm_money(match))
        for match in _HEADCOUNT.finditer(blob):
            heads_by_dept[dept].add(match.group(1))

    contradictions: list[dict[str, Any]] = []
    depts = sorted({*money_by_dept, *heads_by_dept})
    for i, left in enumerate(depts):
        for right in depts[i + 1 :]:
            left_money = money_by_dept.get(left, set())
            right_money = money_by_dept.get(right, set())
            if left_money and right_money and left_money.isdisjoint(right_money):
                contradictions.append(
                    {
                        "trigger": "cross_worker_money_mismatch",
                        "departments": [left, right],
                        "left_values": sorted(left_money),
                        "right_values": sorted(right_money),
                        "resolution": "surface_only",
                        "note": "Part 1 surfaces only; Part 3 arbitration resolves.",
                    }
                )
            left_heads = heads_by_dept.get(left, set())
            right_heads = heads_by_dept.get(right, set())
            if left_heads and right_heads and left_heads.isdisjoint(right_heads):
                contradictions.append(
                    {
                        "trigger": "cross_worker_headcount_mismatch",
                        "departments": [left, right],
                        "left_values": sorted(left_heads),
                        "right_values": sorted(right_heads),
                        "resolution": "surface_only",
                        "note": "Part 1 surfaces only; Part 3 arbitration resolves.",
                    }
                )
    return contradictions
