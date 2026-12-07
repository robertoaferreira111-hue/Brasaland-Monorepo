"""Generator-evaluator iteration loop for one ticket.

``iterations`` counts failed evaluations only. With ``max_iterations`` = 3 there
are at most 3 evaluations and 2 regenerations. A first-pass success stores
``iterations = 0``. Infrastructure errors (LLM failure, timeout, malformed
reply) are retried once, never counted as a pass, and never consume an
iteration. Exhausted or errored sections keep their last draft and
``EvaluationResult``, set ``needs_human_review`` on the stored payload, and
still appear in the Part 3 handoff. The ticket is never discarded.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import UUID

from sqlmodel import select

from data.pipelines.rfp_intake.db import session
from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata, Ticket
from data.pipelines.rfp_response.claim import claim_for_drafting
from data.pipelines.rfp_response.config import max_iterations, reference_fx_cop_per_usd
from data.pipelines.rfp_response.evaluators import evaluate_section
from data.pipelines.rfp_response.generators.plumbing import (
    ChatFn,
    DepartmentContext,
    GeneratedDraft,
    handoff_text,
)
from data.pipelines.rfp_response.handoff import ticket_part1_text
from data.pipelines.rfp_response.models import (
    ComplianceResult,
    EvaluationResult,
    ReadabilityResult,
    RelevanceResult,
)
from data.pipelines.rfp_response.orchestrator import _GENERATORS, _context_for

_STATUS_LOCK = threading.Lock()


@dataclass
class SectionLoopOutcome:
    department_id: str
    ok: bool
    exhausted: bool = False
    infrastructure_error: str | None = None
    iterations: int = 0
    overall_pass: bool = False
    evaluation: EvaluationResult | None = None


@dataclass
class ResponseRunResult:
    ticket_id: UUID
    status: str
    sections: list[SectionLoopOutcome] = field(default_factory=list)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _set_part2_status(ticket_id: UUID, status: str, *, only_from: set[str] | None = None) -> None:
    with _STATUS_LOCK:
        with session() as db:
            ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
            if only_from is not None and ticket.status not in only_from:
                return
            ticket.set_part2_status(status, at=_utcnow())
            db.add(ticket)
            db.commit()


def _is_infra_result(result: EvaluationResult) -> bool:
    if result.infrastructure_error:
        return True
    if any(
        item.startswith("infrastructure_error:")
        for item in result.relevance.findings
    ):
        return True
    if result.readability.details.get("infrastructure_error"):
        return True
    if "EVALUATOR_INFRASTRUCTURE" in result.compliance.rule_ids:
        return True
    return False


def _infra_message(result: EvaluationResult) -> str:
    if result.infrastructure_error:
        return result.infrastructure_error
    for item in result.relevance.findings:
        if item.startswith("infrastructure_error:"):
            return item.split(":", 1)[1].strip()
    detail = result.readability.details.get("error")
    if detail:
        return str(detail)
    for violation in result.compliance.violations:
        if "infrastructure_error:" in violation:
            return violation.split(":", 1)[1].strip()
    return "evaluator infrastructure error"


def _persist_section(
    ticket_id: UUID,
    *,
    draft: GeneratedDraft | None,
    evaluation: EvaluationResult,
    approval_status: str = "pending",
) -> None:
    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == evaluation.department_id,
            )
        ).one()
        if draft is not None:
            row.draft_content = draft.markdown
            row.open_questions = list(draft.open_questions)
        row.evaluation_results = evaluation.to_column()
        row.approval_status = approval_status
        db.add(row)
        db.commit()


def _generate_once(
    department_id: str,
    context: DepartmentContext,
    *,
    feedback: str | None,
    previous_draft: str | None,
    chat: ChatFn | None,
) -> GeneratedDraft:
    generate = _GENERATORS[department_id]
    return generate(
        context,
        feedback_for_generator=feedback,
        previous_draft=previous_draft,
        chat=chat,
    )


def _generate_with_retry(
    department_id: str,
    context: DepartmentContext,
    *,
    feedback: str | None,
    previous_draft: str | None = None,
    chat: ChatFn | None = None,
) -> tuple[GeneratedDraft | None, str | None]:
    try:
        return (
            _generate_once(
                department_id,
                context,
                feedback=feedback,
                previous_draft=previous_draft,
                chat=chat,
            ),
            None,
        )
    except Exception as exc:  # noqa: BLE001
        first = f"{type(exc).__name__}: {exc}"
        try:
            return (
                _generate_once(
                    department_id,
                    context,
                    feedback=feedback,
                    previous_draft=previous_draft,
                    chat=chat,
                ),
                None,
            )
        except Exception as retry_exc:  # noqa: BLE001
            return None, f"{first}; retry: {type(retry_exc).__name__}: {retry_exc}"


def _evaluate_once(
    department_id: str,
    draft: GeneratedDraft,
    context: DepartmentContext,
    *,
    chat: ChatFn | None,
    fx_rate: float | None,
) -> EvaluationResult:
    source = handoff_text(context)
    return evaluate_section(
        department_id,
        draft.markdown,
        source,
        key_aspects=list(context.key_aspects),
        open_questions=list(draft.open_questions),
        ticket_handoff=context.ticket_handoff or None,
        client_name=context.client_name,
        model_open_questions=[],
        fx_rate=fx_rate,
        chat=chat,
    )


def _evaluate_with_retry(
    department_id: str,
    draft: GeneratedDraft,
    context: DepartmentContext,
    *,
    chat: ChatFn | None,
    fx_rate: float | None,
) -> EvaluationResult:
    result = _evaluate_once(
        department_id, draft, context, chat=chat, fx_rate=fx_rate
    )
    if not _is_infra_result(result):
        return result
    retry = _evaluate_once(
        department_id, draft, context, chat=chat, fx_rate=fx_rate
    )
    if _is_infra_result(retry):
        retry.infrastructure_error = _infra_message(retry)
        retry.overall_pass = False
    return retry


def _error_evaluation(department_id: str, message: str) -> EvaluationResult:
    return EvaluationResult(
        department_id=department_id,
        readability=ReadabilityResult(passed=False, score=None, details={"infrastructure_error": True}),
        relevance=RelevanceResult(
            passed=False,
            findings=[f"infrastructure_error: {message}"],
        ),
        compliance=ComplianceResult(
            passed=False,
            rule_ids=["EVALUATOR_INFRASTRUCTURE"],
            violations=[f"infrastructure_error: {message}"],
        ),
        feedback_for_generator=f"Evaluator infrastructure error: {message}",
        iterations=0,
        final=True,
        needs_human_review=True,
        infrastructure_error=message,
        attempts=[],
    )


def _run_department(
    ticket_id: UUID,
    department_id: str,
    context: DepartmentContext,
    *,
    chat: ChatFn | None,
    limit: int,
    fx_rate: float | None,
) -> SectionLoopOutcome:
    attempts: list = []
    feedback: str | None = None
    draft, gen_error = _generate_with_retry(
        department_id, context, feedback=None, previous_draft=None, chat=chat
    )
    if draft is None:
        evaluation = _error_evaluation(department_id, gen_error or "generator failed")
        _persist_section(ticket_id, draft=None, evaluation=evaluation)
        return SectionLoopOutcome(
            department_id=department_id,
            ok=False,
            infrastructure_error=evaluation.infrastructure_error,
            evaluation=evaluation,
        )

    with session() as db:
        row = db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id,
                DepartmentSection.department_id == department_id,
            )
        ).one()
        row.draft_content = draft.markdown
        row.open_questions = list(draft.open_questions)
        row.approval_status = "pending"
        db.add(row)
        db.commit()

    iterations = 0
    while iterations < limit:
        _set_part2_status(
            ticket_id,
            "under_evaluation",
            only_from={"drafting", "under_evaluation"},
        )
        result = _evaluate_with_retry(
            department_id,
            draft,
            context,
            chat=chat,
            fx_rate=fx_rate,
        )
        if _is_infra_result(result):
            message = _infra_message(result)
            evaluation = result.model_copy(deep=True)
            evaluation.iterations = iterations
            evaluation.final = True
            evaluation.needs_human_review = True
            evaluation.infrastructure_error = message
            evaluation.attempts = list(attempts)
            evaluation.overall_pass = False
            _persist_section(ticket_id, draft=draft, evaluation=evaluation)
            return SectionLoopOutcome(
                department_id=department_id,
                ok=False,
                infrastructure_error=message,
                iterations=iterations,
                evaluation=evaluation,
            )

        round_number = len(attempts) + 1
        attempts.append(result.attempt_snapshot(round_number))
        if result.overall_pass:
            evaluation = result.model_copy(deep=True)
            evaluation.iterations = iterations
            evaluation.final = True
            evaluation.needs_human_review = False
            evaluation.attempts = list(attempts)
            _persist_section(ticket_id, draft=draft, evaluation=evaluation)
            return SectionLoopOutcome(
                department_id=department_id,
                ok=True,
                iterations=iterations,
                overall_pass=True,
                evaluation=evaluation,
            )

        iterations += 1
        feedback = result.feedback_for_generator
        if iterations >= limit:
            evaluation = result.model_copy(deep=True)
            evaluation.iterations = iterations
            evaluation.final = True
            evaluation.needs_human_review = True
            evaluation.feedback_for_generator = feedback
            evaluation.attempts = list(attempts)
            evaluation.overall_pass = False
            _persist_section(ticket_id, draft=draft, evaluation=evaluation)
            return SectionLoopOutcome(
                department_id=department_id,
                ok=False,
                exhausted=True,
                iterations=iterations,
                overall_pass=False,
                evaluation=evaluation,
            )

        new_draft, regen_error = _generate_with_retry(
            department_id,
            context,
            feedback=feedback,
            previous_draft=draft.markdown,
            chat=chat,
        )
        if new_draft is None:
            evaluation = result.model_copy(deep=True)
            evaluation.iterations = iterations
            evaluation.final = True
            evaluation.needs_human_review = True
            evaluation.infrastructure_error = regen_error
            evaluation.feedback_for_generator = (
                f"Generator infrastructure error after failed evaluation: {regen_error}"
            )
            evaluation.attempts = list(attempts)
            evaluation.overall_pass = False
            _persist_section(ticket_id, draft=draft, evaluation=evaluation)
            return SectionLoopOutcome(
                department_id=department_id,
                ok=False,
                infrastructure_error=regen_error,
                iterations=iterations,
                evaluation=evaluation,
            )
        draft = new_draft
        with session() as db:
            row = db.exec(
                select(DepartmentSection).where(
                    DepartmentSection.ticket_id == ticket_id,
                    DepartmentSection.department_id == department_id,
                )
            ).one()
            row.draft_content = draft.markdown
            row.open_questions = list(draft.open_questions)
            db.add(row)
            db.commit()

    # Unreachable when limit >= 1; keep a safe fallback.
    evaluation = _error_evaluation(department_id, "loop exited without a final evaluation")
    evaluation.iterations = iterations
    _persist_section(ticket_id, draft=draft, evaluation=evaluation)
    return SectionLoopOutcome(
        department_id=department_id,
        ok=False,
        infrastructure_error=evaluation.infrastructure_error,
        iterations=iterations,
        evaluation=evaluation,
    )


def run_response(
    ticket_id: UUID,
    *,
    chat: ChatFn | None = None,
    already_claimed: bool = False,
) -> ResponseRunResult:
    """Claim (unless already claimed), draft, evaluate, and regenerate per department.

    Department loops run concurrently with separate database sessions. A capped
    or errored department does not block siblings. On completion the ticket is
    ``needs_human_review`` when any section is flagged; otherwise it stays
    ``under_evaluation``.
    """
    if not already_claimed:
        claim_for_drafting(ticket_id)
    limit = max_iterations()
    fx_rate = reference_fx_cop_per_usd()

    with session() as db:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one()
        meta = db.exec(select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)).first()
        sections = list(
            db.exec(
                select(DepartmentSection).where(DepartmentSection.ticket_id == ticket_id)
            ).all()
        )
        payload = dict(ticket.synthesizer_payload or {})
        needed = list(
            (meta.departments_needed if meta is not None else None)
            or payload.get("departments_needed")
            or []
        )
        section_by_id = {row.department_id: row for row in sections}
        ticket_handoff = ticket_part1_text(meta=meta, sections=sections, payload=payload)
        contexts: dict[str, DepartmentContext] = {}
        for department_id in needed:
            section = section_by_id.get(department_id)
            if section is None:
                continue
            contexts[department_id] = _context_for(
                department_id,
                meta=meta,
                section=section,
                payload=payload,
                ticket_handoff=ticket_handoff,
            )

    outcomes: list[SectionLoopOutcome] = []
    workers = [
        department_id
        for department_id in needed
        if department_id in _GENERATORS and department_id in contexts
    ]

    def _one(department_id: str) -> SectionLoopOutcome:
        return _run_department(
            ticket_id,
            department_id,
            contexts[department_id],
            chat=chat,
            limit=limit,
            fx_rate=fx_rate,
        )

    if workers:
        with ThreadPoolExecutor(max_workers=len(workers)) as pool:
            futures = {pool.submit(_one, department_id): department_id for department_id in workers}
            for future in as_completed(futures):
                outcomes.append(future.result())

    for department_id in needed:
        if department_id in {item.department_id for item in outcomes}:
            continue
        message = (
            "LookupError: no department section row"
            if department_id not in contexts
            else f"LookupError: no generator for {department_id}"
        )
        evaluation = _error_evaluation(department_id, message)
        if department_id in section_by_id:
            _persist_section(ticket_id, draft=None, evaluation=evaluation)
        outcomes.append(
            SectionLoopOutcome(
                department_id=department_id,
                ok=False,
                infrastructure_error=message,
                evaluation=evaluation,
            )
        )

    needs_review = any(
        item.exhausted
        or item.infrastructure_error
        or (item.evaluation is not None and item.evaluation.needs_human_review)
        for item in outcomes
    )
    if needs_review:
        _set_part2_status(
            ticket_id,
            "needs_human_review",
            only_from={"drafting", "under_evaluation", "needs_human_review"},
        )
        final_status = "needs_human_review"
    else:
        _set_part2_status(
            ticket_id,
            "under_evaluation",
            only_from={"drafting", "under_evaluation"},
        )
        final_status = "under_evaluation"

    order = {department_id: index for index, department_id in enumerate(needed)}
    outcomes.sort(key=lambda item: order.get(item.department_id, 99))
    return ResponseRunResult(ticket_id=ticket_id, status=final_status, sections=outcomes)
