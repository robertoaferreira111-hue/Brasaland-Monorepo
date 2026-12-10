"""Compile a client proposal and a separate internal review record.

The compiler is deterministic. It does not call a model, and it does not
rewrite, summarize, or reorder approved section text. The same stored inputs
produce the same Markdown bytes for each artifact. ``generated_at`` lives on
the row, not in either artifact.

The client proposal contains only what a client may see. The internal review
record holds the ticket id, annual value, approvals, arbitration, CEO rows,
and guideline results. Guideline checks run on proposal section text only,
never on the review record, ticket id, or timestamps. Results are recorded
and do not block completion.

``synthesize_document`` re-reads readiness under a completion advisory lock
that is not the ``start_approval`` lock. It commits both artifacts, then sets
``done``. A crash between those commits leaves the row in place and the ticket
in ``waiting_for_approval``. The next call marks ``done`` and does not insert
another row. Rows already stored in the older single-document format are not
rewritten by any production path.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

import psycopg
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from data.pipelines.rfp_approval.arbitration import latest_records, readiness_reasons
from data.pipelines.rfp_approval.config import CEO_NAME
from data.pipelines.rfp_approval.decisions import estimate_ticket_annual_value
from data.pipelines.rfp_approval.facts import current_section_facts, refresh_section_facts
from data.pipelines.rfp_approval.graph import ApprovalGateError
from data.pipelines.rfp_approval.models import ApprovalDecision, FinalDocument
from data.pipelines.rfp_intake.constants import DEPARTMENTS, DomainConstraintError
from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
from data.pipelines.rfp_response.config import reference_fx_cop_per_usd
from data.pipelines.rfp_response.evaluators.guidelines import evaluate_guidelines
from data.pipelines.rfp_response.handoff import ticket_part1_text

DEPARTMENT_ORDER = ("marketing", "operaciones", "procurement", "training")
_TRIGGER_ORDER = ("cost-vs-feasibility", "setup-sla-breach", "ceo-threshold")
_MONEY = Decimal("0.01")
_NOT_PROVIDED = "not provided"


class SynthesisBlocked(ApprovalGateError):
    """Readiness is not clear. Nothing was stored and the ticket stays as it is."""

    def __init__(self, reasons: list[str]) -> None:
        self.reasons = list(reasons)
        super().__init__("synthesis blocked: " + ", ".join(self.reasons))


@dataclass(frozen=True)
class StoredDocument:
    ticket_id: UUID
    sections: list[dict[str, str]]
    document_markdown: str
    content_sha256: str
    review_markdown: str | None
    review_sha256: str | None
    total_estimated_value: Decimal | None
    value_source: str | None
    generated_at: datetime


@dataclass(frozen=True)
class CompiledArtifacts:
    proposal_markdown: str
    review_markdown: str
    sections: list[dict[str, str]]
    amount_usd: Decimal
    value_source: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_uuid(value: UUID | str) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise ApprovalGateError(f"invalid ticket id {value!r}") from exc


def _money(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(value).quantize(_MONEY, rounding=ROUND_HALF_UP)


def _money_text(value: Decimal | None) -> str | None:
    quantized = _money(value)
    if quantized is None:
        return None
    return format(quantized, "f")


def _provided(value: str | None) -> str:
    if value is None or not str(value).strip():
        return _NOT_PROVIDED
    return str(value).strip()


def _seconds(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return int((end - start).total_seconds())


def _signed(value: int) -> int:
    value &= 0xFFFFFFFF
    if value >= 0x80000000:
        value -= 0x100000000
    return value


def _completion_keys(ticket_id: UUID) -> tuple[int, int]:
    """A different pair from the start-approval lock for this same ticket."""
    raw = ticket_id.int
    return (
        _signed((raw >> 64) ^ 0x434F4D50),
        _signed((raw & 0xFFFFFFFF) ^ 0x504C4554),
    )


@contextmanager
def _completion_lock(database_url: str, ticket_id: UUID):
    key1, key2 = _completion_keys(ticket_id)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("select pg_advisory_lock(%s, %s)", (key1, key2))
        try:
            yield
        finally:
            conn.execute("select pg_advisory_unlock(%s, %s)", (key1, key2))


def _no_model_chat(**kwargs: Any) -> dict[str, Any]:
    """Answer Part 2 guideline prompts without a model.

    Missing exact pillar phrases fail closed. Open setup wording is not
    treated as a breach. No competitor name is invented.
    """
    del kwargs
    return {
        "pillars_conveyed": False,
        "setup_under_ten": False,
        "names_competitor": False,
        "names": [],
    }


def _quantity_text(value: Decimal) -> str:
    return format(Decimal(value).normalize(), "f")


def _validity_label(fact: dict[str, Any]) -> str | None:
    if fact.get("status") != "present":
        return None
    quantity = fact.get("quantity")
    if isinstance(quantity, Decimal):
        amount = _quantity_text(quantity)
        unit = fact.get("unit_basis") or "days"
        if unit == "days":
            return f"{amount} days"
        return f"{amount} {unit}"
    span = fact.get("span_text")
    if isinstance(span, str) and span.strip():
        return span.strip()
    return "stated"


def _offer_validity(facts: dict[str, list[dict[str, Any]]], ordered: list[str]) -> str:
    stated: list[tuple[str, str]] = []
    for department_id in ordered:
        labels: list[str] = []
        for fact in facts.get(department_id, []):
            if fact.get("field") != "offer_validity":
                continue
            label = _validity_label(fact)
            if label and label not in labels:
                labels.append(label)
        if labels:
            stated.append((department_id, "; ".join(labels)))
    if not stated:
        return "not stated"
    unique = {label for _, label in stated}
    if len(unique) == 1:
        return stated[0][1]
    lines = ["sections do not state one period"]
    lines.extend(f"- {department_id}: {label}" for department_id, label in stated)
    return "\n".join(lines)


def _source_line(source: str, actor: str | None) -> str:
    if source == "budget_range":
        return "parsed from the client budget"
    if source == "manual":
        return f"entered manually by {_provided(actor)}"
    return _NOT_PROVIDED


def _rate_text(rate: float) -> str:
    return format(Decimal(str(rate)).normalize(), "f")


def _cop_line(amount: Decimal, rate: float | None) -> str:
    if rate is None:
        return "not available"
    converted = (amount * Decimal(str(rate))).quantize(_MONEY, rounding=ROUND_HALF_UP)
    return (
        f"{format(converted, 'f')} COP "
        f"(reference conversion at {_rate_text(rate)} COP per 1 USD)"
    )


def _iso(value: datetime | None) -> str:
    if value is None:
        return _NOT_PROVIDED
    return value.isoformat()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _part2_compliance(evaluation: dict[str, Any]) -> tuple[list[str], list[str]]:
    compliance = evaluation.get("compliance")
    if not isinstance(compliance, dict):
        return [], []
    rule_ids = [str(item) for item in (compliance.get("rule_ids") or [])]
    violations = [str(item) for item in (compliance.get("violations") or [])]
    return rule_ids, violations


def _guideline_findings(
    ordered: list[str],
    drafts: dict[str, str],
    evaluations: dict[str, dict[str, Any]],
    *,
    handoff: str,
    client_name: str | None,
    rate: float | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Run Part 2 rules on each section draft. Never on the review record."""
    raw: list[dict[str, Any]] = []
    for department_id in ordered:
        draft = drafts.get(department_id) or ""
        result = evaluate_guidelines(
            draft,
            handoff=handoff,
            client_name=client_name,
            model_open_questions=[],
            fx_rate=rate,
            chat=_no_model_chat,
        )
        for rule_id, violation in zip(result.rule_ids, result.violations, strict=False):
            raw.append(
                {
                    "department_id": department_id,
                    "rule_id": str(rule_id),
                    "violation": str(violation),
                }
            )
        # Keep zip lengths aligned when a result is uneven.
        for rule_id in result.rule_ids[len(result.violations) :]:
            raw.append(
                {
                    "department_id": department_id,
                    "rule_id": str(rule_id),
                    "violation": str(rule_id),
                }
            )

    deduped: list[dict[str, Any]] = []
    index: dict[tuple[str, str, str], int] = {}
    for item in raw:
        key = (item["department_id"], item["rule_id"], item["violation"])
        if key in index:
            continue
        index[key] = len(deduped)
        deduped.append(item)

    by_department: dict[str, list[dict[str, Any]]] = {department_id: [] for department_id in ordered}
    for item in deduped:
        by_department.setdefault(item["department_id"], []).append(item)

    reconciliations: list[str] = []
    for department_id in ordered:
        part2_ids, part2_violations = _part2_compliance(evaluations.get(department_id) or {})
        recheck = by_department.get(department_id) or []
        recheck_ids = [item["rule_id"] for item in recheck]
        recheck_violations = [item["violation"] for item in recheck]
        only_part2 = [rule for rule in part2_ids if rule not in recheck_ids]
        only_recheck = [rule for rule in recheck_ids if rule not in part2_ids]
        shared = [rule for rule in recheck_ids if rule in part2_ids]
        reasons: list[str] = []
        if shared:
            reasons.append(
                "confirmed by both Part 2 and the re-check: " + ", ".join(shared)
            )
        if only_part2:
            reasons.append(
                "recorded by Part 2 only (not repeated by this deterministic re-check): "
                + ", ".join(only_part2)
                + ". Part 2 may have used model wording checks or an earlier draft."
            )
        if only_recheck:
            reasons.append(
                "new in this re-check: "
                + ", ".join(only_recheck)
                + ". The re-check answers Part 2 yes/no prompts as false, so missing "
                "exact pillar phrases fail closed, and open setup wording is not "
                "invented as a breach."
            )
        if not part2_ids and not recheck_ids:
            reasons.append("neither Part 2 nor the re-check recorded a guideline failure")
        if part2_violations and not recheck_violations and not only_part2:
            reasons.append("Part 2 stored violation text that the re-check did not repeat")
        reconciliations.append(
            f"- {department_id}: Part 2 rule_ids={part2_ids or ['none']}; "
            f"re-check rule_ids={recheck_ids or ['none']}. "
            + " ".join(reasons)
        )
    return deduped, reconciliations


def _load_compile_inputs(ticket_id: UUID) -> dict[str, Any]:
    from data.pipelines.rfp_approval.graph import _active_departments

    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one_or_none()
        if ticket is None:
            raise ApprovalGateError(f"no ticket {ticket_id}")
        meta = db.exec(
            select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
        ).one_or_none()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        active = _active_departments(ticket, meta, sections)
        ordered = [department_id for department_id in DEPARTMENT_ORDER if department_id in active]
        by_id = {row.department_id: row for row in sections}
        ceo_rows = list(
            db.exec(
                select(ApprovalDecision).where(ApprovalDecision.ticket_id == ticket_id)
            ).all()
        )
        ceo = [
            row
            for row in ceo_rows
            if row.department_id is None and row.actor == CEO_NAME
        ]
        ceo.sort(key=lambda row: (row.created_at, str(row.decision_id)))
        payload = dict(ticket.synthesizer_payload or {})
        handoff = ticket_part1_text(meta=meta, sections=sections, payload=payload)
        compile_payload = {
            "ordered": ordered,
            "drafts": {
                department_id: by_id[department_id].draft_content or ""
                for department_id in ordered
            },
            "evaluations": {
                department_id: dict(by_id[department_id].evaluation_results or {})
                for department_id in ordered
            },
            "approvers": {
                department_id: by_id[department_id].approver for department_id in ordered
            },
            "approved_at": {
                department_id: by_id[department_id].approved_at for department_id in ordered
            },
            "client_name": None if meta is None else meta.client_name,
            "location": None if meta is None else meta.location,
            "service_type": None if meta is None else meta.service_type,
            "scope": None if meta is None else meta.scope,
            "deadline": None if meta is None else meta.deadline,
            "budget_range": None if meta is None else meta.budget_range,
            "handoff": handoff,
            "ceo": [
                {
                    "decision": row.decision,
                    "actor": row.actor,
                    "comment": row.comment,
                    "annual_value_usd": _money(row.annual_value_usd),
                    "created_at": row.created_at,
                }
                for row in ceo
            ],
        }
    facts: dict[str, list[dict[str, Any]]] = {}
    for department_id in compile_payload["ordered"]:
        refresh_section_facts(ticket_id, department_id)
        facts[department_id] = current_section_facts(ticket_id, department_id)
    compile_payload["facts"] = facts
    estimate = estimate_ticket_annual_value(ticket_id)
    compile_payload["estimate"] = estimate
    compile_payload["records"] = {
        row["trigger_id"]: row for row in latest_records(ticket_id)
    }
    return compile_payload


def render_artifacts(ticket_id: UUID | str) -> CompiledArtifacts:
    """Build the client proposal and the internal review record. Does not write."""
    ticket = _as_uuid(ticket_id)
    data = _load_compile_inputs(ticket)
    estimate = data["estimate"]
    amount = _money(estimate.amount_usd)
    if amount is None or not estimate.evaluable:
        raise SynthesisBlocked(["annual_value_unknown"])
    source = estimate.source
    if source not in {"budget_range", "manual"}:
        raise SynthesisBlocked(["annual_value_unknown"])
    ordered: list[str] = data["ordered"]
    rate = reference_fx_cop_per_usd()

    proposal_lines = [
        "# Final proposal",
        "",
        f"- Client: {_provided(data['client_name'])}",
        f"- Location: {_provided(data['location'])}",
        f"- Service type: {_provided(data['service_type'])}",
        f"- Scope: {_provided(data['scope'])}",
        f"- Deadline: {_provided(data['deadline'])}",
        "",
        "## Offer validity",
        "",
        _offer_validity(data["facts"], ordered),
        "",
    ]
    sections: list[dict[str, str]] = []
    for department_id in ordered:
        draft = data["drafts"][department_id]
        sections.append({"department_id": department_id, "draft_content": draft})
        proposal_lines.append(f"## {department_id}")
        proposal_lines.append("")
        if draft:
            proposal_lines.append(draft)
            if not draft.endswith("\n"):
                proposal_lines.append("")
        else:
            proposal_lines.append("")
    proposal = "\n".join(proposal_lines).rstrip() + "\n"

    findings, reconciliations = _guideline_findings(
        ordered,
        data["drafts"],
        data["evaluations"],
        handoff=data["handoff"],
        client_name=data["client_name"],
        rate=rate,
    )
    reviewed = [
        department_id
        for department_id in ordered
        if bool(data["evaluations"][department_id].get("needs_human_review"))
    ]
    review_lines = [
        "# Internal review record",
        "",
        "This document is internal. It is not part of the client proposal.",
        "",
        f"- Ticket: {ticket}",
        "",
        "## Estimated annual contract value",
        "",
        f"- Amount (USD): {format(amount, 'f')}",
        f"- Source: {_source_line(source, estimate.actor)}",
        f"- COP equivalent: {_cop_line(amount, rate)}",
        "",
        "## Department approvals",
        "",
    ]
    for department_id in ordered:
        review_lines.append(
            f"- {department_id}: {_provided(data['approvers'][department_id])} "
            f"at {_iso(data['approved_at'][department_id])}"
        )
    review_lines.extend(["", "## Human review after exhausted iterations", ""])
    if reviewed:
        review_lines.extend(f"- {department_id}" for department_id in reviewed)
    else:
        review_lines.append("- none")
    review_lines.extend(["", "## Arbitration", ""])
    for trigger_id in _TRIGGER_ORDER:
        record = data["records"].get(trigger_id)
        if record is None:
            review_lines.append(f"- {trigger_id}: not recorded")
            continue
        reason = (record.get("evidence") or {}).get("reason") or _NOT_PROVIDED
        review_lines.append(
            f"- {trigger_id}: outcome {record['outcome']}; "
            f"resolution {record['resolution']}; reason {reason}"
        )
    review_lines.extend(["", "## CEO decision", ""])
    if data["ceo"]:
        for row in data["ceo"]:
            amount_text = _money_text(row["annual_value_usd"]) or _NOT_PROVIDED
            line = (
                f"- {row['decision']} by {row['actor']} for {amount_text} USD "
                f"at {_iso(row['created_at'])}"
            )
            if row["comment"]:
                line += f"; comment: {row['comment']}"
            review_lines.append(line)
    elif estimate.threshold == "above_threshold":
        review_lines.append("- not recorded")
    else:
        review_lines.append("- not required")

    passed = not findings
    review_lines.extend(
        [
            "",
            "## Guideline checks",
            "",
            "These checks are recorded and are not blocking.",
            "They were run on the approved section text in the client proposal only.",
            f"- passed: {str(passed).lower()}",
            "",
            "### Findings",
            "",
        ]
    )
    if findings:
        for item in findings:
            review_lines.append(
                f"- {item['department_id']} / {item['rule_id']}: {item['violation']}"
            )
    else:
        review_lines.append("- none")
    review_lines.extend(["", "### Reconciliation with Part 2", ""])
    review_lines.extend(reconciliations)
    review = "\n".join(review_lines).rstrip() + "\n"
    return CompiledArtifacts(
        proposal_markdown=proposal,
        review_markdown=review,
        sections=sections,
        amount_usd=amount,
        value_source=source,
    )


def render_final_document(ticket_id: UUID | str) -> tuple[str, list[dict[str, str]], Decimal, str]:
    """Compatibility wrapper: returns the client proposal and value fields."""
    compiled = render_artifacts(ticket_id)
    return (
        compiled.proposal_markdown,
        compiled.sections,
        compiled.amount_usd,
        compiled.value_source,
    )


def _copy_document(row: FinalDocument) -> StoredDocument:
    return StoredDocument(
        ticket_id=row.ticket_id,
        sections=list(row.sections or []),
        document_markdown=row.document_markdown or "",
        content_sha256=row.content_sha256 or "",
        review_markdown=row.review_markdown,
        review_sha256=row.review_sha256,
        total_estimated_value=_money(row.total_estimated_value),
        value_source=row.value_source,
        generated_at=row.generated_at,
    )


def _has_proposal(row: FinalDocument | StoredDocument) -> bool:
    return bool(row.document_markdown and row.content_sha256)


def _stored(ticket_id: UUID) -> StoredDocument | None:
    with session() as db:
        row = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
        ).one_or_none()
        if row is None:
            return None
        return _copy_document(row)


def _insert_document(
    ticket_id: UUID,
    compiled: CompiledArtifacts,
) -> tuple[StoredDocument, bool]:
    proposal_hash = _digest(compiled.proposal_markdown)
    review_hash = _digest(compiled.review_markdown)
    with session() as db:
        existing = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
        ).one_or_none()
        if existing is not None:
            return _copy_document(existing), False
        row = FinalDocument.create(
            ticket_id=ticket_id,
            sections=compiled.sections,
            document_markdown=compiled.proposal_markdown,
            content_sha256=proposal_hash,
            review_markdown=compiled.review_markdown,
            review_sha256=review_hash,
            total_estimated_value=compiled.amount_usd,
            value_source=compiled.value_source,
            generated_at=_utcnow(),
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.exec(
                select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
            ).one()
            return _copy_document(existing), False
        db.refresh(row)
        return _copy_document(row), True


def _mark_done(ticket_id: UUID) -> None:
    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        if ticket.status == "done":
            return
        ticket.set_part3_status("done")
        db.add(ticket)
        db.commit()


def synthesize_document(
    ticket_id: UUID | str,
    *,
    database_url: str,
    on_document_stored: Callable[[], None] | None = None,
) -> StoredDocument:
    """Store the proposal and review record, then set ``done``.

    Re-checks readiness from stored state. A second call returns the same row.
    An existing row is never rewritten, including older single-document rows.
    ``on_document_stored`` runs after the document commit and before ``done``.
    """
    ticket = _as_uuid(ticket_id)
    with _completion_lock(database_url, ticket):
        with session() as db:
            current = db.exec(select(Ticket).where(Ticket.ticket_id == ticket)).one_or_none()
            if current is None:
                raise ApprovalGateError(f"no ticket {ticket}")
            status = current.status
        existing = _stored(ticket)
        if status == "done":
            if existing is not None and _has_proposal(existing):
                return existing
            raise DomainConstraintError(
                "ticket is done; further approval changes are refused"
            )
        if existing is not None and _has_proposal(existing):
            ready, reasons = readiness_reasons(ticket)
            if not ready:
                raise SynthesisBlocked(reasons)
            _mark_done(ticket)
            stored = _stored(ticket)
            if stored is None:
                raise ApprovalGateError("final document disappeared after it was stored")
            return stored
        ready, reasons = readiness_reasons(ticket)
        if not ready:
            raise SynthesisBlocked(reasons)
        compiled = render_artifacts(ticket)
        stored, created = _insert_document(ticket, compiled)
        if created and on_document_stored is not None:
            on_document_stored()
        _mark_done(ticket)
        return stored


def complete_if_ready(
    ticket_id: UUID | str,
    *,
    database_url: str,
) -> StoredDocument | None:
    """Complete a ticket when stored readiness is clear. Otherwise change nothing."""
    try:
        return synthesize_document(ticket_id, database_url=database_url)
    except SynthesisBlocked:
        return None


def _decision_view(row: ApprovalDecision) -> dict[str, Any]:
    return {
        "decision_id": str(row.decision_id),
        "department_id": row.department_id,
        "decision": row.decision,
        "actor": row.actor,
        "comment": row.comment,
        "annual_value_usd": _money_text(row.annual_value_usd),
        "created_at": row.created_at.isoformat(),
    }


def approval_progress(ticket_id: UUID | str) -> dict[str, Any]:
    """Stored approval progress for ticket detail and list. Does not open a graph."""
    ticket = _as_uuid(ticket_id)
    with session() as db:
        current = db.exec(select(Ticket).where(Ticket.ticket_id == ticket)).one_or_none()
        if current is None:
            raise ApprovalGateError(f"no ticket {ticket}")
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket)
            ).all()
        )
        document = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket)
        ).one_or_none()
        waiting_at = current.waiting_for_approval_at
        created_at = current.created_at
        done_at = current.done_at
        status = current.status
        markdown = None if document is None else document.document_markdown
        departments = []
        for department_id in DEPARTMENT_ORDER:
            row = next((item for item in sections if item.department_id == department_id), None)
            if row is None:
                continue
            departments.append(
                {
                    "department_id": department_id,
                    "approval_status": row.approval_status,
                    "approver": row.approver,
                    "approved_at": None if row.approved_at is None else row.approved_at.isoformat(),
                    "approval_time_seconds": _seconds(waiting_at, row.approved_at),
                }
            )
    try:
        ready, reasons = readiness_reasons(ticket)
    except ApprovalGateError as exc:
        ready, reasons = False, [str(exc)]
    return {
        "ready": ready,
        "reasons": reasons,
        "final_document_available": status == "done" and bool(markdown),
        "proposal_cycle_time_seconds": _seconds(created_at, done_at) if status == "done" else None,
        "departments": departments,
    }


def approval_overview(ticket_id: UUID | str, *, database_url: str) -> dict[str, Any]:
    """Everything an approval screen reads for one ticket."""
    from data.pipelines.rfp_approval.checkpointer import open_checkpointer
    from data.pipelines.rfp_approval.config import max_change_rounds
    from data.pipelines.rfp_approval.coordinator import (
        _config,
        _interrupt_value,
        compile_coordinator,
    )
    from data.pipelines.rfp_approval.graph import (
        _interrupt_payload,
        _thread_config,
        compile_approval_graph,
    )

    ticket = _as_uuid(ticket_id)
    progress = approval_progress(ticket)
    estimate = estimate_ticket_annual_value(ticket)
    with session() as db:
        current = db.exec(select(Ticket).where(Ticket.ticket_id == ticket)).one()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket)
            ).all()
        )
        decisions = list(
            db.exec(
                select(ApprovalDecision).where(ApprovalDecision.ticket_id == ticket)
            ).all()
        )
        document = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket)
        ).one_or_none()
        status = current.status
        by_id = {row.department_id: row for row in sections}
        decision_views = [
            _decision_view(row)
            for row in sorted(decisions, key=lambda item: (item.created_at, str(item.decision_id)))
        ]
        doc_hash = None if document is None else document.content_sha256
        review_hash = None if document is None else document.review_sha256
        doc_at = None if document is None or document.generated_at is None else document.generated_at.isoformat()
        doc_markdown = None if document is None else document.document_markdown
    pauses: dict[str, dict[str, Any]] = {}
    ceo_payload: dict[str, Any] | None = None
    with open_checkpointer(database_url) as saver:
        graph = compile_approval_graph(
            saver, chat=_no_model_chat, max_change_rounds=max_change_rounds()
        )
        for department_id in DEPARTMENT_ORDER:
            if department_id not in by_id:
                continue
            snapshot = graph.get_state(_thread_config(ticket, department_id))
            if getattr(snapshot, "created_at", None) is None and not (snapshot.values or {}):
                continue
            payload = _interrupt_payload(snapshot)
            values = dict(snapshot.values or {})
            source = payload or values
            next_nodes = tuple(getattr(snapshot, "next", ()) or ())
            task_names = []
            for task in getattr(snapshot, "tasks", ()) or ():
                name = getattr(task, "name", None)
                if name is None and isinstance(task, dict):
                    name = task.get("name")
                if name:
                    task_names.append(str(name))
            regenerating = "regenerate" in next_nodes or "regenerate" in task_names
            error = source.get("regeneration_error")
            if isinstance(error, str):
                error_text = error.strip() or None
            else:
                error_text = None
            pauses[department_id] = {
                "awaiting_decision": payload is not None,
                "change_rounds": int(source.get("change_rounds") or 0),
                "change_limit_reached": bool(source.get("change_limit_reached")),
                "regenerating": regenerating and not error_text,
                "regeneration_error": error_text,
            }
        coordinator = compile_coordinator(saver, database_url=database_url, chat=_no_model_chat)
        ceo_payload = _interrupt_value(coordinator.get_state(_config(ticket)))
    departments = []
    for item in progress["departments"]:
        department_id = item["department_id"]
        section = by_id[department_id]
        pause = pauses.get(department_id, {})
        evaluation = dict(section.evaluation_results or {}) or None
        departments.append(
            {
                **item,
                "owner": DEPARTMENTS[department_id].owner,
                "change_rounds": int(pause.get("change_rounds") or 0),
                "change_limit_reached": bool(pause.get("change_limit_reached")),
                "needs_human_review": bool((section.evaluation_results or {}).get("needs_human_review")),
                "awaiting_decision": bool(pause.get("awaiting_decision")),
                "regenerating": bool(pause.get("regenerating")),
                "regeneration_error": pause.get("regeneration_error"),
                "draft": section.draft_content,
                "evaluation": evaluation,
            }
        )
    records = {row["trigger_id"]: row for row in latest_records(ticket)}
    arbitration = []
    for trigger_id in _TRIGGER_ORDER:
        record = records.get(trigger_id)
        if record is None:
            arbitration.append(
                {
                    "trigger_id": trigger_id,
                    "recorded": False,
                    "outcome": None,
                    "resolution": None,
                    "reason": None,
                    "round": None,
                    "arbiter": None,
                    "escalated": False,
                    "escalated_to": None,
                }
            )
            continue
        arbitration.append(
            {
                "trigger_id": trigger_id,
                "recorded": True,
                "outcome": record["outcome"],
                "resolution": record["resolution"],
                "reason": (record.get("evidence") or {}).get("reason"),
                "round": record["round"],
                "arbiter": record.get("arbiter"),
                "escalated": bool(record.get("escalated")),
                "escalated_to": record.get("escalated_to"),
            }
        )
    above = None
    if estimate.evaluable:
        above = estimate.threshold == "above_threshold"
    available = status == "done" and bool(doc_markdown)
    return {
        "ticket_id": str(ticket),
        "status": status,
        "ready": progress["ready"],
        "reasons": progress["reasons"],
        "proposal_cycle_time_seconds": progress["proposal_cycle_time_seconds"],
        "annual_value": {
            "amount_usd": _money_text(estimate.amount_usd),
            "source": estimate.source,
            "actor": estimate.actor,
            "above_threshold": above,
        },
        "final_document": {
            "available": available,
            "content_sha256": doc_hash if available else None,
            "review_sha256": review_hash if available else None,
            "generated_at": doc_at if available else None,
        },
        "ceo_gate": {
            "awaiting_decision": ceo_payload is not None,
            "annual_value_usd": None if ceo_payload is None else ceo_payload.get("annual_value_usd"),
            "source": None if ceo_payload is None else ceo_payload.get("source"),
            "actor": None if ceo_payload is None else ceo_payload.get("arbiter"),
            "departments_continue": None
            if ceo_payload is None
            else ceo_payload.get("departments_continue"),
        },
        "departments": departments,
        "decisions": decision_views,
        "arbitration": arbitration,
    }
