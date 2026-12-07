"""Shared LLM call for the four department generators.

The Part 1 rule registry does not scope any rule to one department, so every
generator receives the full checklist. Department modules only add the
BRIEFING §2.1 focus for that department.

The stored draft is the model's ``draft_markdown`` with no later edits.
``detect_unsourced_figures`` reports numbers it cannot source and does not
change the text or the open questions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from data.pipelines.rfp_intake.constants import DEPARTMENTS
from data.pipelines.rfp_intake.llm import chat_json
from data.pipelines.rfp_response.config import reference_fx_cop_per_usd
from data.pipelines.rfp_response.figures import FigureFinding, detect_unsourced_figures
from data.pipelines.rfp_response.language import PROPOSAL_LANGUAGE_INSTRUCTION
from data.pipelines.rfp_response.rules import GUIDELINE_RULES

ChatFn = Callable[..., dict[str, Any]]


@dataclass
class DepartmentContext:
    """Part 1 handoff for one department. No PDF path and no full-document markdown."""

    department_id: str
    client_name: str | None = None
    location: str | None = None
    service_type: str | None = None
    scope: str | None = None
    deadline: str | None = None
    budget_range: str | None = None
    needs: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    contact: str = ""
    key_aspects: list[str] = field(default_factory=list)
    prompt_context: str = ""
    contradictions: list[dict[str, Any]] = field(default_factory=list)
    low_classifier_confidence: bool = False
    classifier_confidence: float | None = None
    ticket_handoff: str = ""


@dataclass
class GeneratedDraft:
    department_id: str
    markdown: str
    open_questions: list[str]
    figure_findings: list[FigureFinding] = field(default_factory=list)


def handoff_text(context: DepartmentContext) -> str:
    """Text the figure detector may treat as the Part 1 source for this department."""
    parts = [
        context.client_name or "",
        context.location or "",
        context.service_type or "",
        context.scope or "",
        context.deadline or "",
        context.budget_range or "",
        context.contact,
        context.prompt_context,
        "\n".join(context.needs),
        "\n".join(context.open_questions),
        "\n".join(context.key_aspects),
    ]
    return "\n".join(parts)


def rule_checklist() -> str:
    """Full registry. No rule carries a department scope."""
    lines = []
    for rule in GUIDELINE_RULES:
        lines.append(f"- {rule.rule_id} ({rule.judgment}): {rule.description}")
    return "\n".join(lines)


def render_user(
    context: DepartmentContext,
    feedback_for_generator: str | None,
    *,
    previous_draft: str | None = None,
) -> str:
    fx = reference_fx_cop_per_usd()
    fx_line = (
        "RFP_FX_COP_PER_USD is not set. Do not convert currencies."
        if fx is None
        else (
            f"RFP_FX_COP_PER_USD={fx:g} may convert a money figure that is already "
            "in the handoff. Label that result as a reference exchange rate, not an RFP figure."
        )
    )
    feedback = (feedback_for_generator or "").strip()
    prior = (previous_draft or "").strip()
    if prior and feedback:
        feedback_block = (
            "\n# Revision instructions\n"
            "Revise the previous draft in place. Keep passages that already satisfy "
            "readability, relevance, and compliance. Fix only the cited failures. "
            "Do not rewrite from scratch.\n"
            f"# Evaluator feedback\n{feedback}\n"
            f"# Previous draft\n{prior}\n"
        )
    elif feedback:
        feedback_block = f"\n# Evaluator feedback\n{feedback}\n"
    else:
        feedback_block = "\n# Evaluator feedback\n(none)\n"
    return (
        f"# Department\n{context.department_id}\n"
        f"# Contact\n{context.contact}\n"
        f"# Shared metadata\n"
        f"client_name={context.client_name}\n"
        f"location={context.location}\n"
        f"service_type={context.service_type}\n"
        f"scope={context.scope}\n"
        f"deadline={context.deadline}\n"
        f"budget_range={context.budget_range}\n"
        f"# Needs\n{list(context.needs)}\n"
        f"# Key aspects\n{list(context.key_aspects)}\n"
        f"# Open questions already recorded\n{list(context.open_questions)}\n"
        f"# Department extract\n{context.prompt_context}\n"
        f"# Contradictions\n{list(context.contradictions)}\n"
        f"# low_classifier_confidence\n{context.low_classifier_confidence}\n"
        f"# Exchange rate\n{fx_line}\n"
        f"{feedback_block}"
    )


def system_prompt(department_id: str, focus: str, *, revising: bool = False) -> str:
    dept = DEPARTMENTS[department_id]
    write_line = (
        "Revise the previous draft for this department only. Keep content that "
        "already passes; apply the evaluator feedback. "
        if revising
        else "Write only this department's contribution: "
    )
    return (
        f"You write the {department_id} section of a Brasaland proposal "
        f"for {dept.name} ({dept.owner}). "
        f"{PROPOSAL_LANGUAGE_INSTRUCTION} "
        f"{write_line}{focus} "
        "Reply with one JSON object: "
        '{"draft_markdown":"...","open_questions":["..."]}. '
        "Use only facts in the user message. Never invent a price, volume, date, "
        "or headcount. If a needed figure is absent, write \"to be confirmed\" and "
        "add an open question. Do not resolve contradictions. "
        "Use the brand pillar phrases exactly: consistent quality, warm experience, "
        "speed of service. Do not promise setup or delivery in fewer than 10 business days. "
        "Do not name competitors. State that the offer is valid for 30 days from issuance. "
        "When a price appears, express it in both COP and USD. "
        "If you convert with the configured reference rate, keep that rate in the text "
        "and label the result as a reference conversion, not an RFP figure.\n"
        f"Rules:\n{rule_checklist()}\n"
    )


def complete_draft(
    context: DepartmentContext,
    *,
    department_id: str,
    focus: str,
    feedback_for_generator: str | None = None,
    previous_draft: str | None = None,
    chat: ChatFn | None = None,
) -> GeneratedDraft:
    """Call the model once and store its markdown unchanged. No second call."""
    if context.department_id != department_id:
        raise ValueError(
            f"{department_id} generator received department_id {context.department_id!r}"
        )
    call = chat or chat_json
    revising = bool((previous_draft or "").strip() and (feedback_for_generator or "").strip())
    raw = call(
        system=system_prompt(department_id, focus, revising=revising),
        user=render_user(
            context,
            feedback_for_generator,
            previous_draft=previous_draft,
        ),
    )
    if not isinstance(raw, dict) or not isinstance(raw.get("draft_markdown"), str):
        raise ValueError(f"{department_id} generator returned malformed JSON")
    markdown = raw["draft_markdown"]
    model_questions: list[str] = []
    open_questions = list(context.open_questions)
    for question in raw.get("open_questions") or []:
        text = str(question).strip()
        if text and text not in open_questions:
            model_questions.append(text)
            open_questions.append(text)
    source = (context.ticket_handoff or "").strip() or handoff_text(context)
    findings = detect_unsourced_figures(
        markdown,
        source,
        reference_fx_cop_per_usd(),
        model_open_questions=model_questions,
    )
    return GeneratedDraft(
        department_id=department_id,
        markdown=markdown,
        open_questions=open_questions,
        figure_findings=findings,
    )
