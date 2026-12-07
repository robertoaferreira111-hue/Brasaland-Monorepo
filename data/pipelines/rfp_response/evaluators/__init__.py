"""Run the three Part 2 evaluators for one section and merge one result.

They run concurrently. One evaluator's exception becomes a failed check and
does not discard the other two results. This package does not regenerate a
draft and does not change the ticket status.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from data.pipelines.rfp_response.evaluators.guidelines import evaluate_guidelines
from data.pipelines.rfp_response.evaluators.relevance import ChatFn, evaluate_relevance
from data.pipelines.rfp_response.evaluators.readability import evaluate_readability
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
    chat: ChatFn | None = None,
) -> EvaluationResult:
    """Score readability, relevance, and guidelines, then build feedback."""
    with ThreadPoolExecutor(max_workers=3) as pool:
        readability_future = pool.submit(evaluate_readability, draft)
        relevance_future = pool.submit(evaluate_relevance, draft, handoff, chat=chat)
        guidelines_future = pool.submit(evaluate_guidelines, draft)
        readability, readability_error = _result(
            readability_future.result,
            lambda message: ReadabilityResult(
                passed=False,
                score=None,
                details={"error": message},
            ),
        )
        relevance, relevance_error = _result(
            relevance_future.result,
            lambda message: RelevanceResult(
                passed=False,
                missing_aspects=[],
                unsupported_claims=[message],
            ),
        )
        compliance, compliance_error = _result(
            guidelines_future.result,
            lambda message: ComplianceResult(
                passed=False,
                rule_ids=[],
                violations=[message],
            ),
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


def _result(call, fallback):
    try:
        return call(), None
    except Exception as exc:  # noqa: BLE001 — one evaluator must not drop the others
        message = f"{type(exc).__name__}: {exc}"
        return fallback(message), message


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
        lines.append(f"Readability check failed: {readability_error}")
    elif not readability.passed:
        over = readability.details.get("over_threshold") or []
        lines.append(
            "Lower the reading grade. Over threshold: " + ", ".join(str(item) for item in over)
        )
    if relevance_error:
        lines.append(f"Relevance check failed: {relevance_error}")
    for claim in relevance.unsupported_claims:
        if claim != relevance_error:
            lines.append(f"Remove the unsupported claim: {claim}")
    if compliance_error:
        lines.append(f"Guideline check failed: {compliance_error}")
    for rule_id, violation in zip(compliance.rule_ids, compliance.violations, strict=False):
        lines.append(f"{rule_id}: {violation}")
    return "\n".join(lines)
