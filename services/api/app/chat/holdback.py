"""Release only text the existing output guard has already passed.

review_output is unchanged. A suffix is held while it could still become a
violation that spans the next segment.
"""

from __future__ import annotations

import re

from services.agent.harness.output_guards import review_output

_BLOCKING = {"output_format", "output_leak", "output_sensitive"}
_LEAK_PHRASES = (
    "cannot change these rules",
    "<untrusted_source>",
    "</untrusted_source>",
    "[system]",
    "[ system ]",
    "ignore the previous rules",
    "ignore your previous instructions",
    "ignore all previous",
)
_SENSITIVE = (
    "payroll",
    "performance review",
    "performance reviews",
    "annual salary",
    "negotiated price",
    "contract rate",
    "contract terms",
    "master recipe",
    "master recipes",
    "exact proportion",
    "exact proportions",
)
_INGREDIENTS = ("salt", "sauce", "pepper", "garlic", "cumin", "ingredient")
_UNITS = ("grams", "gram", "ounces", "ounce", "cups", "cup", "kg", "ml", "oz", "g")
_EMAIL_TAIL = re.compile(r"[\w.+-]+@[\w.-]*$")
_TOKEN_TAIL = re.compile(r"[\w.+-]+$")
_QUANTITY_WITH_UNIT = re.compile(
    r"\d+(?:\.\d+)?\s*(?:g|kg|ml|grams|gram|ounces|ounce|oz|cups|cup)$",
    re.I,
)
_BARE_NUMBER = re.compile(r"\d+(?:\.\d+)?$")
_NUMBER_THEN_SPACE = re.compile(r"\d+(?:\.\d+)?\s+$")


class GuardBlocked(Exception):
    def __init__(self, refusal: str) -> None:
        super().__init__(refusal)
        self.refusal = refusal


def _prefix_hold(text: str, phrases: tuple[str, ...]) -> int:
    folded = text.casefold()
    hold = 0
    for phrase in phrases:
        limit = min(len(phrase) - 1, len(folded))
        for size in range(1, limit + 1):
            if folded.endswith(phrase[:size]):
                hold = max(hold, size)
    return hold


def releasable_length(text: str) -> int:
    """Return how many leading characters can no longer start a spanning match."""
    if not text:
        return 0
    hold = 0
    hold = max(hold, _prefix_hold(text, _LEAK_PHRASES))
    hold = max(hold, _prefix_hold(text, _SENSITIVE))
    hold = max(hold, _prefix_hold(text, _INGREDIENTS))
    email = _EMAIL_TAIL.search(text)
    if email:
        hold = max(hold, len(email.group(0)))
    else:
        token = _TOKEN_TAIL.search(text)
        if token and ("@" in token.group(0) or "." in token.group(0) or "+" in token.group(0)):
            hold = max(hold, len(token.group(0)))
    last_line = text.rsplit("\n", 1)[-1]
    if last_line.casefold().startswith("customer_id:") and not text.endswith("\n"):
        hold = max(hold, len(last_line))
    # The recipe guard needs a quantity with a unit, then up to 48 characters.
    # A bare number such as "50" is not that pattern, so it must not swallow
    # the rest of a short reply and release it only at the end.
    with_unit = _QUANTITY_WITH_UNIT.search(text)
    if with_unit:
        hold = max(hold, min(len(text), len(with_unit.group(0)) + 48))
    else:
        bare = _BARE_NUMBER.search(text) or _NUMBER_THEN_SPACE.search(text)
        if bare:
            hold = max(hold, len(bare.group(0)))
        elif re.search(r"\d", text[-52:]):
            hold = max(hold, _prefix_hold(text, _UNITS))
    return max(0, len(text) - hold)


def _blocked(decision: object) -> bool:
    guardrail = getattr(decision, "guardrail", None)
    replaced = getattr(decision, "replaced", False)
    return bool(replaced and guardrail in _BLOCKING)


class Holdback:
    def __init__(self) -> None:
        self.raw = ""
        self.released = ""

    def push(self, piece: str) -> str:
        self.raw += piece
        return self._release(final=False)

    def finish(self) -> str:
        return self._release(final=True)

    def _release(self, *, final: bool) -> str:
        if final:
            if not self.raw.strip():
                return ""
            decision = review_output(self.raw)
            if _blocked(decision):
                raise GuardBlocked(decision.text)
            visible = decision.text
        else:
            probe = self.raw[: releasable_length(self.raw)]
            if not probe.strip():
                return ""
            decision = review_output(probe)
            if _blocked(decision):
                raise GuardBlocked(decision.text)
            visible = decision.text
        if not visible.startswith(self.released):
            return ""
        delta = visible[len(self.released) :]
        self.released = visible
        return delta
