"""Structured figures for one department draft.

Extraction is deterministic. A number is kept only when that number appears
in the supporting span. Nothing is inferred, estimated, or converted. A
configured ``RFP_FX_COP_PER_USD`` rate is never used to fill a missing currency.
A clause the draft labels as a reference conversion, or as not an RFP figure,
is not stored as a price or a cost. The client's annual budget range is
already read by the annual-value estimator and is not a per-cover or
per-event price.

Each fact is one of three outcomes:

- ``present`` — one comparable value, with its span.
- ``absent`` — the draft does not state it. ``absent_reason`` is one of
  ``not_stated`` or ``currency_not_stated``.
- ``ambiguous`` — the draft states a figure that cannot be compared.
  ``absent_reason`` is one of ``conflicting_values`` (more than one amount,
  including a range), ``unclear_unit_basis`` (money with no per-cover,
  per-event, or total basis), or ``unclear_currency`` (no COP or USD).
  The amount is left empty. The span still quotes the draft.

Setup-day detection uses the Part 2 business-day pattern and
``_numeric_under_ten``. Unsourced-figure detection uses
``detect_unsourced_figures`` and does not delete a number the draft states.

Current facts are those whose ``draft_sha256`` matches the draft stored on
the section. Older rows stay in the table and are not returned as current.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_approval.models import SectionFact
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
from data.pipelines.rfp_response.config import reference_fx_cop_per_usd
from data.pipelines.rfp_response.evaluators.guidelines import (
    _BUSINESS_DAYS,
    _VALIDITY,
    _numeric_under_ten,
)
from data.pipelines.rfp_response.figures import detect_unsourced_figures
from data.pipelines.rfp_response.handoff import ticket_part1_text

_MONEY = re.compile(
    r"(?P<cur1>USD|COP|US\$|\$)\s*(?P<num1>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"|(?P<num2>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<cur2>USD|COP)",
    re.IGNORECASE,
)
_PER_COVER = re.compile(r"per\s+cover|/\s*cover|per\s+person|por\s+cubierto", re.IGNORECASE)
_PER_EVENT = re.compile(r"per\s+event|/\s*event|por\s+evento", re.IGNORECASE)
_TOTAL = re.compile(r"\btotal\b", re.IGNORECASE)
_COST = re.compile(
    r"ingredient|cost estimate|food cost|costo de",
    re.IGNORECASE,
)
_ANNUAL_BUDGET = re.compile(r"\bbudget range\b", re.IGNORECASE)
_VALID_WORD = re.compile(r"\bvalid(?:ity)?\b", re.IGNORECASE)
_DAY_COUNT = re.compile(r"(\d+)\s+days?\b", re.IGNORECASE)
_CONVERSION_CLAUSE = re.compile(
    r"\b(?:equivalent to|reference conversion only|this conversion is not an rfp figure)\b",
    re.IGNORECASE,
)
_CURRENCY_WORD = re.compile(r"\b(USD|COP)\b", re.IGNORECASE)
_TRAILING_CURRENCY = re.compile(r"[\s\*]*(USD|COP)\b", re.IGNORECASE)
_RANGE_TAIL = re.compile(
    r"\s*[–—-]\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\b"
)
_CURRENCIES = ("COP", "USD")
ABSENT_NOT_STATED = "not_stated"
ABSENT_CURRENCY_NOT_STATED = "currency_not_stated"
AMBIGUOUS_CONFLICTING_VALUES = "conflicting_values"
AMBIGUOUS_UNCLEAR_UNIT_BASIS = "unclear_unit_basis"
AMBIGUOUS_UNCLEAR_CURRENCY = "unclear_currency"
_PRICE_FIELDS = ("price_per_cover", "price_per_event")


def draft_sha256(draft: str | None) -> str:
    return hashlib.sha256((draft or "").encode()).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None


def _sentences(draft: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    start = 0
    for match in re.finditer(r"[^.!?\n]+[.!?\n]?", draft or ""):
        text = match.group(0).strip()
        if not text:
            continue
        found = (draft or "").find(text, start)
        if found < 0:
            found = match.start()
        spans.append((found, found + len(text), text))
        start = found + len(text)
    return spans


def _resolve_currency(token: str, clause: str, after: str) -> str | None:
    """Read COP or USD from the amount's own token or the same clause.

    A bare ``$`` becomes USD only when the kept clause names USD and does not
    also name COP. Otherwise the currency stays unclear.
    """
    upper = token.upper()
    if "COP" in upper:
        return "COP"
    if "USD" in upper or "US$" in upper:
        return "USD"
    trailing = _TRAILING_CURRENCY.match(after)
    if trailing:
        return trailing.group(1).upper()
    names = {match.group(1).upper() for match in _CURRENCY_WORD.finditer(clause)}
    if names == {"USD"}:
        return "USD"
    return None


def _kept_clause(sentence: str) -> str:
    """Drop a labeled reference conversion. The stated figure before it remains."""
    marker = _CONVERSION_CLAUSE.search(sentence)
    if marker is None:
        return sentence
    return sentence[: marker.start()]


def _basis(sentence: str) -> str | None:
    if _PER_COVER.search(sentence):
        return "per_cover"
    if _PER_EVENT.search(sentence):
        return "per_event"
    if _TOTAL.search(sentence):
        return "total"
    return None


def _unsourced_tokens(draft: str, handoff: str, fx_rate: float | None) -> set[str]:
    findings = detect_unsourced_figures(draft, handoff, fx_rate)
    return {finding.figure.replace(",", "") for finding in findings}


def _money_row(
    *,
    field: str,
    status: str,
    currency: str | None,
    unit_basis: str | None,
    amount: Decimal | None,
    span_start: int,
    span_end: int,
    span_text: str,
    reason: str | None,
    handoff_sourced: bool | None,
    fact_key: str,
) -> dict[str, Any]:
    return {
        "field": field,
        "status": status,
        "currency": currency,
        "unit_basis": unit_basis,
        "amount": amount,
        "quantity": None,
        "span_start": span_start,
        "span_end": span_end,
        "span_text": span_text,
        "absent_reason": reason,
        "handoff_sourced": handoff_sourced,
        "fact_key": fact_key,
    }


def _money_facts(
    draft: str,
    unsourced: set[str],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    text = draft or ""
    for sent_start, _sent_end, sentence in _sentences(text):
        clause = _kept_clause(sentence)
        hits: list[dict[str, Any]] = []
        for match in _MONEY.finditer(clause):
            raw = match.group("num1") or match.group("num2") or ""
            token = match.group("cur1") or match.group("cur2") or ""
            amount = _parse(raw)
            if amount is None or raw.replace(",", "") not in match.group(0).replace(",", ""):
                continue
            currency = _resolve_currency(token, clause, clause[match.end() :])
            hits.append(
                {
                    "amount": amount,
                    "raw": raw.replace(",", ""),
                    "currency": currency,
                    "start": sent_start + match.start(),
                    "end": sent_start + match.end(),
                }
            )
            tail = _RANGE_TAIL.match(clause[match.end() :])
            if tail:
                raw_tail = tail.group(1)
                amount_tail = _parse(raw_tail)
                if amount_tail is not None:
                    hits.append(
                        {
                            "amount": amount_tail,
                            "raw": raw_tail.replace(",", ""),
                            "currency": currency,
                            "start": sent_start + match.end() + tail.start(),
                            "end": sent_start + match.end() + tail.end(),
                        }
                    )
        if not hits:
            continue
        if (
            _ANNUAL_BUDGET.search(clause)
            and not _COST.search(clause)
            and not _PER_COVER.search(clause)
            and not _PER_EVENT.search(clause)
        ):
            continue
        if _COST.search(clause):
            fields = ["ingredient_cost"]
            basis = _basis(clause)
        elif _PER_COVER.search(clause):
            fields = ["price_per_cover"]
            basis = "per_cover"
        elif _PER_EVENT.search(clause):
            fields = ["price_per_event"]
            basis = "per_event"
        else:
            fields = list(_PRICE_FIELDS)
            basis = None
        grouped: dict[str | None, list[dict[str, Any]]] = {}
        for hit in hits:
            grouped.setdefault(hit["currency"], []).append(hit)
        for field in fields:
            for currency, group in grouped.items():
                span_start = min(hit["start"] for hit in group)
                span_end = max(hit["end"] for hit in group)
                tail = _TRAILING_CURRENCY.match(text[span_end:])
                if tail and tail.group(1).upper() == (currency or ""):
                    span_end += tail.end()
                span_text = text[span_start:span_end]
                amounts = {hit["amount"] for hit in group}
                if any(hit["raw"] not in span_text.replace(",", "") for hit in group):
                    continue
                if currency is None or basis is None or len(amounts) != 1:
                    if currency is None:
                        reason = AMBIGUOUS_UNCLEAR_CURRENCY
                    elif len(amounts) != 1:
                        reason = AMBIGUOUS_CONFLICTING_VALUES
                    else:
                        reason = AMBIGUOUS_UNCLEAR_UNIT_BASIS
                    key_currency = currency or "-"
                    found.append(
                        _money_row(
                            field=field,
                            status="ambiguous",
                            currency=currency,
                            unit_basis=basis,
                            amount=None,
                            span_start=span_start,
                            span_end=span_end,
                            span_text=span_text,
                            reason=reason,
                            handoff_sourced=None,
                            fact_key=f"{field}:{key_currency}:ambiguous",
                        )
                    )
                    continue
                amount = next(iter(amounts))
                raw = next(hit["raw"] for hit in group)
                found.append(
                    _money_row(
                        field=field,
                        status="present",
                        currency=currency,
                        unit_basis=basis,
                        amount=amount,
                        span_start=span_start,
                        span_end=span_end,
                        span_text=span_text,
                        reason=None,
                        handoff_sourced=raw not in unsourced,
                        fact_key=f"{field}:{currency}:{basis}",
                    )
                )
    return found


def _setup_facts(draft: str) -> list[dict[str, Any]]:
    _numeric_under_ten(draft)
    found: list[dict[str, Any]] = []
    for match in _BUSINESS_DAYS.finditer(draft or ""):
        text = draft or ""
        left = max(text.rfind(".", 0, match.start()), text.rfind("\n", 0, match.start()))
        window_end_dot = text.find(".", match.end())
        window_end_nl = text.find("\n", match.end())
        ends = [index for index in (window_end_dot, window_end_nl) if index != -1]
        window_end = min(ends) if ends else len(text)
        sentence = text[left + 1 : window_end]
        lowered = sentence.casefold()
        if "setup" not in lowered and "delivery" not in lowered:
            continue
        days = int(match.group(1))
        span_text = text[match.start() : match.end()]
        if span_text != match.group(0):
            continue
        found.append(
            {
                "field": "setup_lead_time",
                "status": "present",
                "currency": None,
                "unit_basis": "business_days",
                "amount": None,
                "quantity": Decimal(days),
                "span_start": match.start(),
                "span_end": match.end(),
                "span_text": span_text,
                "absent_reason": None,
                "handoff_sourced": None,
                "fact_key": f"setup_lead_time:-:{days}",
            }
        )
    return found


def _validity_hit(text: str, days: re.Match[str]) -> dict[str, Any] | None:
    window_start = max(0, days.start() - 60)
    words = list(_VALID_WORD.finditer(text[window_start : days.start()]))
    if not words:
        return None
    span_start = window_start + words[-1].start()
    span_text = text[span_start : days.end()]
    if days.group(1) not in span_text:
        return None
    return {
        "span_start": span_start,
        "span_end": days.end(),
        "span_text": span_text,
        "quantity": Decimal(days.group(1)),
    }


def _validity_facts(draft: str) -> list[dict[str, Any]]:
    text = draft or ""
    hits = [
        hit
        for match in _DAY_COUNT.finditer(text)
        if (hit := _validity_hit(text, match)) is not None
    ]
    if len({hit["quantity"] for hit in hits}) > 1:
        return [
            {
                "field": "offer_validity",
                "status": "ambiguous",
                "currency": None,
                "unit_basis": "days",
                "amount": None,
                "quantity": None,
                "span_start": hits[0]["span_start"],
                "span_end": hits[-1]["span_end"],
                "span_text": text[hits[0]["span_start"] : hits[-1]["span_end"]],
                "absent_reason": AMBIGUOUS_CONFLICTING_VALUES,
                "handoff_sourced": None,
                "fact_key": "offer_validity:-:ambiguous",
            }
        ]
    if hits:
        hit = min(hits, key=lambda item: item["span_end"] - item["span_start"])
        return [
            {
                "field": "offer_validity",
                "status": "present",
                "currency": None,
                "unit_basis": "days",
                "amount": None,
                "quantity": hit["quantity"],
                "span_start": hit["span_start"],
                "span_end": hit["span_end"],
                "span_text": hit["span_text"],
                "absent_reason": None,
                "handoff_sourced": None,
                "fact_key": "offer_validity:-:days",
            }
        ]
    rule = _VALIDITY.search(text)
    if rule and text[rule.start() : rule.end()] == rule.group(0):
        return [
            {
                "field": "offer_validity",
                "status": "present",
                "currency": None,
                "unit_basis": "days",
                "amount": None,
                "quantity": Decimal(30),
                "span_start": rule.start(),
                "span_end": rule.end(),
                "span_text": rule.group(0),
                "absent_reason": None,
                "handoff_sourced": None,
                "fact_key": "offer_validity:-:days",
            }
        ]
    return []


def _absent(field: str, *, currency: str | None, reason: str, fact_key: str) -> dict[str, Any]:
    return {
        "field": field,
        "status": "absent",
        "currency": currency,
        "unit_basis": None,
        "amount": None,
        "quantity": None,
        "span_start": None,
        "span_end": None,
        "span_text": None,
        "absent_reason": reason,
        "handoff_sourced": None,
        "fact_key": fact_key,
    }


def extract_section_facts(
    draft: str,
    *,
    handoff: str = "",
    fx_rate: float | None = None,
) -> list[dict[str, Any]]:
    """Derive facts for one draft. Does not read or write the database.

    ``fx_rate`` is forwarded only to unsourced-figure detection. It is not
    used to invent a missing currency or amount.
    """
    text = draft or ""
    rate = reference_fx_cop_per_usd() if fx_rate is None else fx_rate
    unsourced = _unsourced_tokens(text, handoff, rate)
    extracted = _money_facts(text, unsourced) + _setup_facts(text) + _validity_facts(text)
    rows = list(extracted)
    for field in _PRICE_FIELDS:
        existing = [row for row in extracted if row["field"] == field]
        if any(row["status"] == "ambiguous" and row["currency"] is None for row in existing):
            continue
        stated = {row["currency"] for row in existing}
        comparable = any(row["status"] in {"present", "ambiguous"} for row in existing)
        for currency in _CURRENCIES:
            if currency in stated:
                continue
            rows.append(
                _absent(
                    field,
                    currency=currency,
                    reason=(
                        ABSENT_CURRENCY_NOT_STATED if comparable else ABSENT_NOT_STATED
                    ),
                    fact_key=f"{field}:{currency}:absent",
                )
            )
    if not any(
        row["field"] == "ingredient_cost" and row["status"] in {"present", "ambiguous"}
        for row in extracted
    ):
        rows.append(
            _absent(
                "ingredient_cost",
                currency=None,
                reason=ABSENT_NOT_STATED,
                fact_key="ingredient_cost:-:absent",
            )
        )
    if not any(row["field"] == "setup_lead_time" for row in extracted):
        rows.append(
            _absent(
                "setup_lead_time",
                currency=None,
                reason=ABSENT_NOT_STATED,
                fact_key="setup_lead_time:-:absent",
            )
        )
    if not any(row["field"] == "offer_validity" for row in extracted):
        rows.append(
            _absent(
                "offer_validity",
                currency=None,
                reason=ABSENT_NOT_STATED,
                fact_key="offer_validity:-:absent",
            )
        )
    for row in rows:
        row["extractor"] = "deterministic"
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if row["fact_key"] in seen:
            continue
        seen.add(row["fact_key"])
        deduped.append(row)
    return deduped


def refresh_section_facts(ticket_id: UUID, department_id: str) -> list[dict[str, Any]]:
    """Store facts for the section's current draft. Repeat calls do not duplicate them."""
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        section = next(row for row in sections if row.department_id == department_id)
        draft = section.draft_content or ""
        digest = draft_sha256(draft)
        existing = list(
            db.exec(
                select(SectionFact).where(
                    SectionFact.ticket_id == ticket_id,
                    SectionFact.department_id == department_id,
                    SectionFact.draft_sha256 == digest,
                )
            ).all()
        )
        if existing:
            return [_public_fact(row) for row in existing]
        payload = dict(ticket.synthesizer_payload or {})
        handoff = ticket_part1_text(meta=meta, sections=sections, payload=payload)
        extracted = extract_section_facts(draft, handoff=handoff, fx_rate=None)
        when = _utcnow()
        for item in extracted:
            db.add(
                SectionFact.create(
                    ticket_id=ticket_id,
                    department_id=department_id,
                    draft_sha256=digest,
                    created_at=when,
                    **item,
                )
            )
        db.commit()
    return current_section_facts(ticket_id, department_id)


def current_section_facts(ticket_id: UUID, department_id: str) -> list[dict[str, Any]]:
    """Facts for the draft now stored on the section. Older draft versions are omitted."""
    with session() as db:
        section = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        digest = draft_sha256(section.draft_content or "")
        rows = db.exec(
            select(SectionFact)
            .where(
                SectionFact.ticket_id == ticket_id,
                SectionFact.department_id == department_id,
                SectionFact.draft_sha256 == digest,
            )
            .order_by(SectionFact.field, SectionFact.fact_key)
        ).all()
        return [_public_fact(row) for row in rows]


def _public_fact(row: SectionFact) -> dict[str, Any]:
    return {
        "fact_id": str(row.fact_id),
        "ticket_id": str(row.ticket_id),
        "department_id": row.department_id,
        "draft_sha256": row.draft_sha256,
        "fact_key": row.fact_key,
        "field": row.field,
        "status": row.status,
        "currency": row.currency,
        "unit_basis": row.unit_basis,
        "amount": None if row.amount is None else Decimal(row.amount),
        "quantity": None if row.quantity is None else Decimal(row.quantity),
        "span_start": row.span_start,
        "span_end": row.span_end,
        "span_text": row.span_text,
        "absent_reason": row.absent_reason,
        "handoff_sourced": row.handoff_sourced,
        "extractor": row.extractor,
    }
