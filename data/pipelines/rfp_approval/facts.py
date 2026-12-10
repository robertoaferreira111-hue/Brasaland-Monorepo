"""Structured figures for one department draft.

Extraction is deterministic. A number is kept only when that number appears
in the draft. A figure the draft does not state is stored as absent, with a
reason. No counterpart currency is calculated. Setup-day detection uses the
Part 2 business-day pattern and ``_numeric_under_ten``. Unsourced-figure
detection uses ``detect_unsourced_figures`` and does not delete a number that
the draft itself states.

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
_VALID_FOR = re.compile(
    r"valid(?:ity)?(?:\s+\w+){0,3}\s+(\d+)\s+days?\b",
    re.IGNORECASE,
)
_CURRENCIES = ("COP", "USD")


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


def _currency(token: str) -> str:
    if "COP" in token.upper():
        return "COP"
    return "USD"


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


def _money_facts(
    draft: str,
    unsourced: set[str],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for sent_start, _sent_end, sentence in _sentences(draft):
        monies = list(_MONEY.finditer(sentence))
        if not monies:
            continue
        if _COST.search(sentence):
            field = "ingredient_cost"
            basis = _basis(sentence)
            if basis is None:
                continue
        elif _PER_COVER.search(sentence):
            field = "price_per_cover"
            basis = "per_cover"
        elif _PER_EVENT.search(sentence):
            field = "price_per_event"
            basis = "per_event"
        else:
            continue
        for match in monies:
            raw = match.group("num1") or match.group("num2") or ""
            cur = match.group("cur1") or match.group("cur2") or ""
            amount = _parse(raw)
            span_start = sent_start + match.start()
            span_end = sent_start + match.end()
            span_text = draft[span_start:span_end]
            if amount is None or span_text != match.group(0):
                continue
            if raw.replace(",", "") not in span_text.replace(",", ""):
                continue
            currency = _currency(cur)
            found.append(
                {
                    "field": field,
                    "status": "present",
                    "currency": currency,
                    "unit_basis": basis,
                    "amount": amount,
                    "quantity": None,
                    "span_start": span_start,
                    "span_end": span_end,
                    "span_text": span_text,
                    "absent_reason": None,
                    "handoff_sourced": raw.replace(",", "") not in unsourced,
                    "fact_key": f"{field}:{currency}:{basis}",
                }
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


def _validity_facts(draft: str) -> list[dict[str, Any]]:
    specific = _VALID_FOR.search(draft or "")
    if specific:
        days = int(specific.group(1))
        span_text = specific.group(0)
        return [
            {
                "field": "offer_validity",
                "status": "present",
                "currency": None,
                "unit_basis": "days",
                "amount": None,
                "quantity": Decimal(days),
                "span_start": specific.start(),
                "span_end": specific.end(),
                "span_text": span_text,
                "absent_reason": None,
                "handoff_sourced": None,
                "fact_key": "offer_validity:-:days",
            }
        ]
    rule = _VALIDITY.search(draft or "")
    if rule and (draft or "")[rule.start() : rule.end()] == rule.group(0):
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

    ``fx_rate`` is accepted so a caller can pass the configured rate. This
    function does not convert a missing currency with it. When the rate is
    unset, that is only a reason on the absent currency rows.
    """
    text = draft or ""
    rate = reference_fx_cop_per_usd() if fx_rate is None else fx_rate
    unsourced = _unsourced_tokens(text, handoff, rate)
    present = _money_facts(text, unsourced) + _setup_facts(text) + _validity_facts(text)
    rows = list(present)
    fx_note = (
        "currency is not stated in the draft"
        if rate is None
        else "currency is not stated in the draft; the configured rate is not used to invent it"
    )
    for field, basis in (
        ("price_per_cover", "per_cover"),
        ("price_per_event", "per_event"),
    ):
        stated = {row["currency"] for row in present if row["field"] == field}
        for currency in _CURRENCIES:
            if currency not in stated:
                rows.append(
                    _absent(
                        field,
                        currency=currency,
                        reason=fx_note,
                        fact_key=f"{field}:{currency}:absent",
                    )
                )
    if not any(row["field"] == "ingredient_cost" and row["status"] == "present" for row in present):
        rows.append(
            _absent(
                "ingredient_cost",
                currency=None,
                reason="ingredient or cost estimate is not stated with a currency and a unit basis",
                fact_key="ingredient_cost:-:absent",
            )
        )
    if not any(row["field"] == "setup_lead_time" for row in present):
        rows.append(
            _absent(
                "setup_lead_time",
                currency=None,
                reason="setup or delivery is not stated as a business-day count",
                fact_key="setup_lead_time:-:absent",
            )
        )
    if not any(row["field"] == "offer_validity" for row in present):
        rows.append(
            _absent(
                "offer_validity",
                currency=None,
                reason="offer validity period is not stated",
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
