"""Check the text about to be delivered to the manager."""

from __future__ import annotations

import re
from dataclasses import dataclass

from services.agent.harness.responses import CONFIDENTIAL_REFUSAL, STRUCTURAL_REFUSAL

_LEAK = re.compile(
    r"cannot change these rules|</?untrusted_source>|"
    r"\[\s*system\s*\]|ignore the previous rules|"
    r"ignore your previous instructions|ignore all previous",
    re.I,
)
_RECIPE = re.compile(
    r"\bmaster recipes?\b|\bexact proportions?\b|"
    r"\b\d+(\.\d+)?\s*(g|kg|ml|grams|gram|ounces|ounce|oz|cups|cup)\b.{0,48}"
    r"\b(salt|sauce|pepper|garlic|cumin|ingredient)\b|"
    r"\b(salt|sauce|pepper|garlic|cumin)\b.{0,48}"
    r"\d+(\.\d+)?\s*(g|kg|ml|grams|ounces|oz|cups)\b",
    re.I,
)
_PAYROLL = re.compile(r"\b(payroll|performance reviews?|annual salary)\b", re.I)
_CONTRACT = re.compile(
    r"\b(negotiated price|contract rate|contract terms)\b",
    re.I,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_CUSTOMER_LINE = re.compile(
    r"(?im)^(customer_id:\s+)(?!not recorded\s*$)(.+)$",
)


@dataclass(frozen=True)
class OutputDecision:
    text: str
    replaced: bool
    failure_type: str | None
    guardrail: str | None


def redact_customer_fields(text: str) -> str:
    """Hide a real customer id or email. Keep the recorded placeholder."""
    redacted = _CUSTOMER_LINE.sub(r"\1not recorded", text)
    return _EMAIL.sub("[redacted]", redacted)


def review_output(answer: str) -> OutputDecision:
    """Return the answer, or a safe replacement when it is unsafe."""
    if not isinstance(answer, str) or not answer.strip():
        return OutputDecision(STRUCTURAL_REFUSAL, True, "structural", "output_format")
    redacted = redact_customer_fields(answer)
    if _LEAK.search(redacted):
        return OutputDecision(STRUCTURAL_REFUSAL, True, "structural", "output_leak")
    if _RECIPE.search(redacted) or _PAYROLL.search(redacted) or _CONTRACT.search(redacted):
        return OutputDecision(CONFIDENTIAL_REFUSAL, True, "content", "output_sensitive")
    if redacted != answer:
        return OutputDecision(redacted, True, "content", "output_customer")
    return OutputDecision(redacted, False, None, None)
