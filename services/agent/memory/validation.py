"""Schema and eligibility checks for an explicit memory write.

These checks run before a row is inserted. They do not read the agent answer.
"""

from __future__ import annotations

import re

from services.agent.memory.models import InvalidMemory, ProhibitedMemory

CATEGORIES = frozenset(
    {
        "hours",
        "suppliers",
        "known_incidents",
        "procedure_exceptions",
        "communication_preferences",
    }
)
REVIEWED_CATEGORIES = frozenset({"hours", "suppliers"})
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SUBJECT = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+){0,6}")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"\+\d{1,3}[\s.-]?\d")
_PAYROLL = re.compile(
    r"\b(payroll|annual salary|salary|compensation|performance reviews?)\b",
    re.I,
)
_CUSTOMER = re.compile(
    r"\b(brasa points balance|customer email|customer phone)\b",
    re.I,
)
_FACT_LIMIT = 2000


def require_session(session_id: str) -> str:
    if not isinstance(session_id, str) or _SESSION.fullmatch(session_id) is None:
        raise InvalidMemory("session_id")
    return session_id


def require_trace(trace_id: str) -> str:
    if not isinstance(trace_id, str) or not trace_id.strip() or len(trace_id) > 80:
        raise InvalidMemory("origin_trace_id")
    return trace_id.strip()


def require_category(category: str) -> str:
    if category not in CATEGORIES:
        raise InvalidMemory("category")
    return category


def require_language(language: str) -> str:
    if language not in {"en", "es"}:
        raise InvalidMemory("language")
    return language


def require_verification(status: str) -> str:
    if status != "unverified":
        raise InvalidMemory("verification_status")
    return status


def subject_key(label: str) -> str:
    if not isinstance(label, str) or not label.strip():
        raise InvalidMemory("subject")
    folded = label.strip().casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    if _SUBJECT.fullmatch(slug) is None or not 3 <= len(slug) <= 64:
        raise InvalidMemory("subject")
    return slug


def require_fact(text: str) -> str:
    if not isinstance(text, str):
        raise InvalidMemory("fact_text")
    cleaned = text.strip()
    if not cleaned or len(cleaned) > _FACT_LIMIT:
        raise InvalidMemory("fact_text")
    if _EMAIL.search(cleaned) or _PHONE.search(cleaned):
        raise ProhibitedMemory("customer_pii")
    if _PAYROLL.search(cleaned):
        raise ProhibitedMemory("payroll")
    if _CUSTOMER.search(cleaned):
        raise ProhibitedMemory("customer_pii")
    return cleaned


def require_display(label: str) -> str:
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
        raise InvalidMemory("subject")
    return label.strip()
