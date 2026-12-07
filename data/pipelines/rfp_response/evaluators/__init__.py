"""Run the three Part 2 evaluators for one section and merge one result.

They run concurrently and share no mutable state. An evaluator infrastructure
error (LLM or timeout) is reported distinctly from a content failure and is
never treated as a pass. This package does not write to the database and does
not change the ticket status.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from data.pipelines.rfp_response.evaluators.guidelines import ChatFn, evaluate_guidelines
from data.pipelines.rfp_response.evaluators.readability import evaluate_readability
from data.pipelines.rfp_response.evaluators.relevance import evaluate_relevance
from data.pipelines.rfp_response.models import (
    ComplianceResult,
    EvaluationResult,
    ReadabilityResult,
    RelevanceResult,
)


def evaluate_section(
    department_id: str,
    draft: str,
    handoff: str,
    *,
    key_aspects: list[str] | None = None,
    open_questions: list[str] | None = None,
    ticket_handoff: str | None = None,
    client_name: str | None = None,
    model_open_questions: list[str] | None = None,
    fx_rate: float | None = None,
    chat: ChatFn | None = None,
) -> EvaluationResult:
    """Score readability, relevance, and guidelines, then build feedback.

    ``handoff`` is the grounding text for relevance. ``ticket_handoff`` is the
    full Part 1 ticket text used for unsourced-figure checks; when omitted,
    ``handoff`` is used.
    """
    figure_source = ticket_handoff if ticket_handoff is not None else handoff
    with ThreadPoolExecutor(max_workers=3) as pool:
        readability_future = pool.submit(evaluate_readability, draft)
        relevance_future = pool.submit(
            evaluate_relevance,
            draft,
            handoff,
            key_aspects=key_aspects,
            open_questions=open_questions,
            chat=chat,
        )
        guidelines_future = pool.submit(
            evaluate_guidelines,
            draft,
            handoff=figure_source,
            client_name=client_name,
            model_open_questions=model_open_questions,
            fx_rate=fx_rate,
            chat=chat,
        )
        try:
            readability = readability_future.result()
            readability_error = None
        except Exception as exc:  # noqa: BLE001
            readability_error = f"{type(exc).__name__}: {exc}"
            readability = ReadabilityResult(
                passed=False,
                score=None,
                details={"infrastructure_error": True, "error": readability_error},
            )
        try:
            relevance = relevance_future.result()
            relevance_error = None
        except Exception as exc:  # noqa: BLE001
            relevance_error = f"{type(exc).__name__}: {exc}"
            relevance = RelevanceResult(
                passed=False,
                missing_aspects=[],
                unsupported_claims=[],
                findings=[f"infrastructure_error: {relevance_error}"],
            )
        try:
            compliance = guidelines_future.result()
            compliance_error = None
        except Exception as exc:  # noqa: BLE001
            compliance_error = f"{type(exc).__name__}: {exc}"
            compliance = ComplianceResult(
                passed=False,
                rule_ids=["EVALUATOR_INFRASTRUCTURE"],
                violations=[f"infrastructure_error: {compliance_error}"],
            )
    feedback = _feedback(
        readability,
        relevance,
        compliance,
        readability_error,
        relevance_error,
        compliance_error,
    )
    return EvaluationResult(
        department_id=department_id,
        readability=readability,
        relevance=relevance,
        compliance=compliance,
        feedback_for_generator=feedback,
    )


def _feedback(
    readability: ReadabilityResult,
    relevance: RelevanceResult,
    compliance: ComplianceResult,
    readability_error: str | None,
    relevance_error: str | None,
    compliance_error: str | None,
) -> str:
    lines: list[str] = []
    if readability_error:
        lines.append(
            f"Evaluator infrastructure error (readability): {readability_error}"
        )
    elif not readability.passed:
        over = readability.details.get("over_threshold") or []
        lines.append(
            "Lower the reading grade. Over threshold: "
            + ", ".join(str(item) for item in over)
            + f". Details: {readability.details}"
        )
    if relevance_error:
        lines.append(f"Evaluator infrastructure error (relevance): {relevance_error}")
    else:
        for aspect in relevance.missing_aspects:
            lines.append(
                "Address the missing aspect without inventing RFP content: "
                "restate the handoff fact, or state it as to-be-confirmed and add "
                "it to the open questions. Keep the rest of the draft. "
                f"Aspect: {aspect}"
            )
        for claim in relevance.unsupported_claims:
            lines.append(
                "Remove or soften the unsupported claim without rewriting the "
                f"whole draft: {claim}"
            )
        for finding in relevance.findings:
            if finding.startswith("infrastructure_error:"):
                continue
            lines.append(f"Note (non-failing): {finding}")
    if compliance_error:
        lines.append(
            f"Evaluator infrastructure error (compliance): {compliance_error}"
        )
    for rule_id, violation in zip(compliance.rule_ids, compliance.violations, strict=False):
        if rule_id == "EVALUATOR_INFRASTRUCTURE":
            continue
        lines.append(f"{rule_id}: {violation}")
    if lines:
        lines.insert(
            0,
            "Revise the previous draft in place. Preserve content that already "
            "passes; fix only the failures below.",
        )
    return "\n".join(lines)
