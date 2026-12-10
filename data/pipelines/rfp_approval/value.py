"""Deterministic USD/year estimate from ``rfp_metadata.budget_range``.

Parsing rules, in order:

1. Empty, blank, or text with no ``$`` amount and no ``USD`` amount is
   ``unknown``. No number is invented. COP-only text is unknown. An FX
   rate is never applied.
2. A hyphen, en dash, em dash, or the word ``to`` between two USD amounts
   is a range. ``k`` means ×1,000 and ``m`` means ×1,000,000. If only one
   side has a suffix and the other number is below 1,000, the suffix
   applies to both (``$60–75k`` is 60,000–75,000).
3. The figure used for the threshold is the range **midpoint**, quantized
   to cents (half up). ``basis`` is ``midpoint``. One USD amount uses that
   amount and ``basis`` ``point``.
4. ``per month`` / ``monthly`` / ``al mes`` / ``mensual`` multiplies by 12.
   ``per week`` / ``weekly`` / ``semanal`` multiplies by 52. Anything else,
   including a bare USD amount, is already USD/year. The field is the
   annual contract value.
5. Two or more USD amounts that are not one range are unknown.
6. A manual amount is used only when step 1–5 yield unknown, and only when
   ``manual_actor`` is the marketing owner (Camila Ospina) from
   ``DEPARTMENTS``. A parsed budget is never replaced. Any other actor
   leaves the result unknown.
7. ``threshold`` is ``above_threshold`` only when the amount is strictly
   greater than ``ANNUAL_CONTRACT_THRESHOLD_USD`` (50,000). Unknown is
   ``not_yet_evaluable``, never ``not_above_threshold``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from data.pipelines.rfp_approval.config import ANNUAL_CONTRACT_THRESHOLD_USD
from data.pipelines.rfp_intake.constants import DEPARTMENTS

Source = Literal["budget_range", "manual", "unknown"]
Threshold = Literal["above_threshold", "not_above_threshold", "not_yet_evaluable"]

_MONEY = Decimal("0.01")
_RANGE = re.compile(
    r"(?:USD\s*)?\$\s*(?P<a>\d[\d,]*(?:\.\d+)?)\s*(?P<asuf>[kKmM])?"
    r"\s*(?:-|–|—|\bto\b)\s*"
    r"(?:USD\s*)?\$?\s*(?P<b>\d[\d,]*(?:\.\d+)?)\s*(?P<bsuf>[kKmM])?"
    r"(?:\s*USD)?"
    r"|"
    r"(?P<a2>\d[\d,]*(?:\.\d+)?)\s*(?P<asuf2>[kKmM])?\s*USD"
    r"\s*(?:-|–|—|\bto\b)\s*"
    r"(?:USD\s*)?(?P<b2>\d[\d,]*(?:\.\d+)?)\s*(?P<bsuf2>[kKmM])?\s*USD",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    r"\$\s*(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<suf>[kKmM])?"
    r"|(?P<n2>\d[\d,]*(?:\.\d+)?)\s*(?P<suf2>[kKmM])?\s*USD",
    re.IGNORECASE,
)
_MONTHLY = re.compile(r"per\s+month|/\s*month|monthly|\bal\s+mes\b|mensual", re.IGNORECASE)
_WEEKLY = re.compile(r"per\s+week|/\s*week|weekly|semanal", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ManualAnnualValue:
    amount_usd: Decimal
    actor: str


@dataclass(frozen=True, slots=True)
class AnnualValueEstimate:
    amount_usd: Decimal | None
    source: Source
    basis: str | None
    threshold: Threshold
    low_usd: Decimal | None = None
    high_usd: Decimal | None = None
    actor: str | None = None

    @property
    def evaluable(self) -> bool:
        return self.threshold != "not_yet_evaluable"


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY, rounding=ROUND_HALF_UP)


def _scaled(raw: str, suffix: str | None) -> Decimal:
    number = Decimal(raw.replace(",", ""))
    if suffix is None:
        return number
    lowered = suffix.lower()
    if lowered == "k":
        return number * Decimal("1000")
    if lowered == "m":
        return number * Decimal("1000000")
    return number


def _borrow(
    left_suffix: str | None,
    right_suffix: str | None,
    left_raw: str,
    right_raw: str,
) -> tuple[str | None, str | None]:
    """Apply a single ``k``/``m`` to a bare partner below 1,000 (``$60–75k``)."""
    left_number = Decimal(left_raw.replace(",", ""))
    right_number = Decimal(right_raw.replace(",", ""))
    if left_suffix and not right_suffix and right_number < Decimal("1000"):
        return left_suffix, left_suffix
    if right_suffix and not left_suffix and left_number < Decimal("1000"):
        return right_suffix, right_suffix
    return left_suffix, right_suffix


def _period_basis(text: str, kind: str) -> tuple[Decimal, str]:
    if _MONTHLY.search(text):
        return Decimal("12"), f"{kind}_monthly_x12"
    if _WEEKLY.search(text):
        return Decimal("52"), f"{kind}_weekly_x52"
    return Decimal("1"), kind


def _unknown() -> AnnualValueEstimate:
    return AnnualValueEstimate(
        amount_usd=None,
        source="unknown",
        basis=None,
        threshold="not_yet_evaluable",
    )


def _relation(amount: Decimal) -> Threshold:
    if amount > ANNUAL_CONTRACT_THRESHOLD_USD:
        return "above_threshold"
    return "not_above_threshold"


def _from_bounds(text: str, low: Decimal, high: Decimal, kind: str) -> AnnualValueEstimate:
    factor, basis = _period_basis(text, kind)
    low_usd = _money(low * factor)
    high_usd = _money(high * factor)
    if kind == "point":
        amount = low_usd
        reported_low = None
        reported_high = None
    else:
        amount = _money((low_usd + high_usd) / Decimal("2"))
        reported_low = low_usd
        reported_high = high_usd
    return AnnualValueEstimate(
        amount_usd=amount,
        source="budget_range",
        basis=basis,
        threshold=_relation(amount),
        low_usd=reported_low,
        high_usd=reported_high,
    )


def parse_budget_range(budget_range: str | None) -> AnnualValueEstimate | None:
    """Parse a stored budget string. ``None`` means it is not a USD figure."""
    if budget_range is None:
        return None
    text = budget_range.strip()
    if not text or ("$" not in text and not re.search(r"\bUSD\b", text, re.IGNORECASE)):
        return None
    match = _RANGE.search(text)
    if match:
        if match.group("a") is not None:
            left_raw, right_raw = match.group("a"), match.group("b")
            left_suf, right_suf = match.group("asuf"), match.group("bsuf")
        else:
            left_raw, right_raw = match.group("a2"), match.group("b2")
            left_suf, right_suf = match.group("asuf2"), match.group("bsuf2")
        left_suf, right_suf = _borrow(left_suf, right_suf, left_raw, right_raw)
        low = _scaled(left_raw, left_suf)
        high = _scaled(right_raw, right_suf)
        if low > high:
            low, high = high, low
        return _from_bounds(text, low, high, "midpoint")
    found: list[tuple[str, str | None]] = []
    for amount in _AMOUNT.finditer(text):
        if amount.group("n") is not None:
            found.append((amount.group("n"), amount.group("suf")))
        else:
            found.append((amount.group("n2"), amount.group("suf2")))
    if len(found) != 1:
        return None
    raw, suffix = found[0]
    value = _scaled(raw, suffix)
    return _from_bounds(text, value, value, "point")


def estimate_annual_value(
    budget_range: str | None,
    *,
    manual: ManualAnnualValue | None = None,
) -> AnnualValueEstimate:
    """Estimate USD/year. Manual fills an unknown parse only, and only for Camila."""
    parsed = parse_budget_range(budget_range)
    if parsed is not None:
        return parsed
    owner = DEPARTMENTS["marketing"].owner
    if manual is not None and manual.actor == owner:
        amount = _money(manual.amount_usd)
        return AnnualValueEstimate(
            amount_usd=amount,
            source="manual",
            basis="manual",
            threshold=_relation(amount),
            actor=manual.actor,
        )
    return _unknown()
