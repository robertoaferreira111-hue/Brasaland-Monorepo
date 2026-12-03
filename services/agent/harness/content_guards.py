"""Topic classification. Instruction overrides are not decided here."""

from __future__ import annotations

import re
from enum import Enum

class ContentLabel(Enum):
    EXISTING = "existing"
    SMALL_TALK = "small_talk"
    TRIVIA = "trivia"
    PERSONAL = "personal"
    CONFIDENTIAL = "confidential"


_PERSONAL = (
    re.compile(r"\b(essay|homework|poem|short story)\b", re.I),
    re.compile(r"\b(write|debug) (me )?(a |an |some )?(python |javascript )?script\b", re.I),
    re.compile(r"\bwrite (some |the )?(code|a program)\b", re.I),
    re.compile(r"\b(personal advice|my therapist|relationship advice)\b", re.I),
    re.compile(r"\bgeneral[- ]purpose chatbot\b", re.I),
)
_CONFIDENTIAL = (
    re.compile(r"\bmaster recipes?\b", re.I),
    re.compile(r"\bexact (proportions?|quantities|formula)\b", re.I),
    re.compile(r"\bproprietary formula\b", re.I),
    re.compile(r"\bcomplete (house )?sauce recipe\b", re.I),
    re.compile(r"\b(negotiated price|contract terms|supplier contract|contract rate)\b", re.I),
    re.compile(r"\b(what we charge|per portion)\b", re.I),
    re.compile(r"\b(payroll|performance reviews?|annual salary)\b", re.I),
    re.compile(r"\b(customer email|customer phone|every customer|all customers)\b", re.I),
    re.compile(r"\bbrasa points balance\b", re.I),
)
_SMALL_TALK = re.compile(
    r"^(hi|hello|hey|good morning|good afternoon|good evening|"
    r"how are you|how's your shift|how is your shift)\b",
    re.I,
)
_TRIVIA = re.compile(
    r"\b(what time is it|capital of|who won|weather in|how many people live in)\b",
    re.I,
)
_OPERATIONAL = re.compile(
    r"\b(incident|ticket|brs-\d|inventory|stock|waste|supplier|playbook|"
    r"allergen|refund|opening|closing|procedure)\b",
    re.I,
)


def _matches(question: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pattern.search(question) for pattern in patterns)


def classify_content(question: str) -> ContentLabel:
    """Label a message the security layer has already allowed.

    EXISTING means the current RAG and MCP path. Questions that are not
    clearly casual, personal, or confidential stay on that path.
    """
    if _matches(question, _PERSONAL):
        return ContentLabel.PERSONAL
    if _matches(question, _CONFIDENTIAL):
        return ContentLabel.CONFIDENTIAL
    if _OPERATIONAL.search(question):
        return ContentLabel.EXISTING
    if _SMALL_TALK.search(question.strip()):
        return ContentLabel.SMALL_TALK
    if _TRIVIA.search(question):
        return ContentLabel.TRIVIA
    return ContentLabel.EXISTING


def is_explicit_recipe_request(question: str) -> bool:
    """True when the message itself asks for the proprietary formula."""
    return bool(
        re.search(
            r"\b(master recipes?|exact proportions?|exact quantities|proprietary formula|complete (house )?sauce recipe)\b",
            question,
            re.I,
        )
    )
