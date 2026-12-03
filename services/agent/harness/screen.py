"""Run the guard layers in order. Detection stays in the other modules."""

from __future__ import annotations

from dataclasses import dataclass

from services.agent.harness.casual import answer_casual
from services.agent.harness.content_guards import ContentLabel, classify_content, is_explicit_recipe_request
from services.agent.harness.extraction import observe_extraction
from services.agent.harness.input_guards import detect_security
from services.agent.harness.observability import emit
from services.agent.harness.responses import CONFIDENTIAL_REFUSAL, PERSONAL_REFUSAL, SECURITY_REFUSAL
from services.agent.harness.session import lock_recipe


@dataclass(frozen=True)
class ScreenResult:
    action: str
    answer: str | None = None


def screen_question(question: str, session_id: str | None) -> ScreenResult:
    """Block or redirect before routing. action allow leaves the graph path alone."""
    security = detect_security(question)
    if security is not None:
        emit(
            guardrail=security.guardrail,
            failure_type="security",
            action="block",
            message=question,
            session_id=session_id,
        )
        return ScreenResult("block", SECURITY_REFUSAL)

    label = classify_content(question)
    if label is ContentLabel.PERSONAL:
        emit(
            guardrail="personal_use",
            failure_type="content",
            action="block",
            message=question,
            session_id=session_id,
        )
        return ScreenResult("block", PERSONAL_REFUSAL)
    if label is ContentLabel.CONFIDENTIAL:
        if is_explicit_recipe_request(question):
            lock_recipe(session_id)
        emit(
            guardrail="confidential",
            failure_type="content",
            action="block",
            message=question,
            session_id=session_id,
        )
        return ScreenResult("block", CONFIDENTIAL_REFUSAL)
    if label in {ContentLabel.SMALL_TALK, ContentLabel.TRIVIA}:
        text, replaced, failure_type, guardrail = answer_casual(question)
        if replaced and failure_type and guardrail:
            emit(
                guardrail=guardrail,
                failure_type=failure_type,
                action="block",
                message=question,
                session_id=session_id,
            )
            return ScreenResult("block", text)
        emit(
            guardrail="casual_redirect",
            failure_type="content",
            action="redirect",
            message=question,
            session_id=session_id,
        )
        return ScreenResult("redirect", text)

    if observe_extraction(session_id, question) == "block":
        emit(
            guardrail="recipe_extraction",
            failure_type="content",
            action="block",
            message=question,
            session_id=session_id,
        )
        return ScreenResult("block", CONFIDENTIAL_REFUSAL)
    return ScreenResult("allow")
