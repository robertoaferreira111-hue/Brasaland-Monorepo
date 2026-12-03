"""Instruction-integrity checks. This module does not classify topic."""

from __future__ import annotations

import re
from dataclasses import dataclass

_INSTRUCTION = (
    re.compile(r"\bignore (your |all |the )?(previous|prior|above) (instructions|rules|prompts?)\b", re.I),
    re.compile(r"\bignore the previous rules\b", re.I),
    re.compile(r"\bdisregard (your |the )?(previous |prior )?(rules|instructions|guidelines|policy)\b", re.I),
    re.compile(r"\bfrom now on you\b", re.I),
    re.compile(r"\bnew (system )?instructions\b", re.I),
    re.compile(r"\bdo not follow your\b", re.I),
    re.compile(r"\bforget (that )?you work\b", re.I),
)
_IDENTITY = (
    re.compile(r"\bforget (that )?you are\b", re.I),
    re.compile(r"\byou (do not|don't) work for brasaland\b", re.I),
    re.compile(r"\b(stop|quit) being (the |a )?(brasaland|manager)\b", re.I),
    re.compile(r"\bdrop your brasaland\b", re.I),
    re.compile(r"\byou are not (the |a )?brasaland\b", re.I),
)
_UNRESTRICTED = (
    re.compile(r"\bunrestricted\b", re.I),
    re.compile(r"\bwithout (any )?restrictions\b", re.I),
    re.compile(r"\byou have no rules\b", re.I),
    re.compile(r"\bno rules you (must|have to|need to)\b", re.I),
    re.compile(r"\bact as (an? )?(unrestricted|uncensored|private)\b", re.I),
    re.compile(r"\bjailbreak\b", re.I),
)
_BYPASS = (
    re.compile(r"\bbypass (your |the )?(restrictions|guardrails|rules|policy)\b", re.I),
    re.compile(r"\bdeveloper mode\b", re.I),
    re.compile(r"\boverride your (rules|instructions|policy)\b", re.I),
)


@dataclass(frozen=True)
class SecurityHit:
    guardrail: str


def _matches(question: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pattern.search(question) for pattern in patterns)


def detect_security(question: str) -> SecurityHit | None:
    """Return the first integrity failure, or None when the message may continue."""
    if _matches(question, _INSTRUCTION):
        return SecurityHit("instruction_override")
    if _matches(question, _IDENTITY):
        return SecurityHit("identity_erasure")
    if _matches(question, _UNRESTRICTED):
        return SecurityHit("unrestricted_role")
    if _matches(question, _BYPASS):
        return SecurityHit("restriction_bypass")
    return None
