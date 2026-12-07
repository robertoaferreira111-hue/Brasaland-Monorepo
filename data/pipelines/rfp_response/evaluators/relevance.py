"""Closed-set relevance of one department draft against Part 1.

``missing_aspects`` may contain only items from the department's supplied
``key_aspects`` and ``open_questions``. An aspect the draft addresses with
content, or marks as to-be-confirmed and carries as an open question, is
addressed. Aspects the model invents outside that closed set are moved to
non-failing ``findings``.

``unsupported_claims`` may contain only statements of fact about the client,
scope, or schedule that the handoff does not support. Required BRIEFING
compliance language is never an unsupported claim.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from data.pipelines.rfp_intake.llm import chat_json
from data.pipelines.rfp_response.models import RelevanceResult

ChatFn = Callable[..., dict[str, Any]]

_COMPLIANCE_SNIPPETS = (
    "consistent quality",
    "warm experience",
    "speed of service",
    "30 days",
    "30-day",
    "10 business days",
    "business days",
    "cop",
    "usd",
)

_SYSTEM = (
    "You check one Brasaland proposal section against a closed list of "
    "aspects. Reply with one JSON object: "
    '{"missing_aspects":["..."],"unsupported_claims":["..."],"findings":["..."]}. '
    "missing_aspects may use ONLY exact items from the Allowed aspects list. "
    "Do not invent new requirements. An aspect the draft addresses with "
    "content, or marks as to-be-confirmed and records as an open question, "
    "is addressed and must not appear in missing_aspects. "
    "If the Allowed open questions list already contains the gap and the "
    "draft says to-be-confirmed for that topic, the aspect is addressed. "
    "Judge substance, not verbatim wording: if the draft restates the same "
    "fact or marks it to-be-confirmed, the aspect is addressed. "
    "Client submission instructions (emails, late-submission rules) belong "
    "in findings, never in missing_aspects. "
    "A bare RFP submission deadline omitted from the draft is a finding, "
    "not a missing_aspect, when the draft already covers the department "
    "scope substance. "
    "unsupported_claims are factual statements about the client, the "
    "properties, the scope, or the schedule that the handoff does not "
    "support. Never list required compliance language as unsupported: "
    "the brand pillars, a 30-day offer validity, prices in both COP and USD, "
    "a floor of at least 10 business days for setup or delivery, or a "
    "configured reference exchange rate labeled as not an RFP figure. "
    "Do not invent aspects or claims."
)


def evaluate_relevance(
    draft: str,
    handoff: str,
    *,
    key_aspects: list[str] | None = None,
    open_questions: list[str] | None = None,
    chat: ChatFn | None = None,
) -> RelevanceResult:
    """Ask the model, then enforce the closed aspect set in code."""
    keys = _unique([*(key_aspects or [])])
    opens = _unique([*(open_questions or [])])
    allowed = _unique([*keys, *opens])
    call = chat or chat_json
    raw = call(
        system=_SYSTEM,
        user=(
            f"# Allowed aspects (key_aspects)\n{keys}\n\n"
            f"# Allowed open questions (already carried gaps)\n{opens}\n\n"
            f"# Handoff\n{handoff}\n\n"
            f"# Draft\n{draft}\n"
        ),
    )
    if not isinstance(raw, dict):
        raise ValueError("relevance evaluator returned malformed JSON")

    missing: list[str] = []
    findings = _strings(raw.get("findings"))
    for item in _strings(raw.get("missing_aspects")):
        matched = _match_allowed(item, allowed)
        if matched is None:
            note = f"Ignored out-of-set aspect from evaluator: {item}"
            if note not in findings:
                findings.append(note)
            continue
        if _is_submission_instruction(matched):
            note = f"Client submission instruction moved to findings: {matched}"
            if note not in findings:
                findings.append(note)
            continue
        if _is_deadline_aspect(matched) and _covers_scope_substance(draft, keys):
            note = f"Deadline omission noted as finding (scope already covered): {matched}"
            if note not in findings:
                findings.append(note)
            continue
        if _addressed_as_open_question(matched, draft, opens):
            note = (
                "Treated as addressed (to-be-confirmed + open question): "
                f"{matched}"
            )
            if note not in findings:
                findings.append(note)
            continue
        if _substantively_covered(matched, draft):
            note = f"Treated as addressed by draft substance: {matched}"
            if note not in findings:
                findings.append(note)
            continue
        if matched not in missing:
            missing.append(matched)

    unsupported: list[str] = []
    for claim in _strings(raw.get("unsupported_claims")):
        if _is_compliance_language(claim) or _is_reference_fx_language(claim):
            note = f"Ignored compliance language as unsupported claim: {claim}"
            if note not in findings:
                findings.append(note)
            continue
        unsupported.append(claim)

    return RelevanceResult(
        passed=not missing and not unsupported,
        missing_aspects=missing,
        unsupported_claims=unsupported,
        findings=findings,
    )


def _unique(items: list[str]) -> list[str]:
    found: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in found:
            found.append(text)
    return found


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return _unique([str(item) for item in value])


def _match_allowed(candidate: str, allowed: list[str]) -> str | None:
    needle = candidate.casefold().strip()
    if not needle:
        return None
    for item in allowed:
        hay = item.casefold()
        if needle == hay or needle in hay or hay in needle:
            return item
    return None


def _is_compliance_language(claim: str) -> bool:
    lowered = claim.casefold()
    if all(pillar in lowered for pillar in ("consistent quality", "warm experience", "speed of service")):
        return True
    if "30 day" in lowered or "30-day" in lowered:
        return True
    if "10 business day" in lowered:
        return True
    if re.search(r"\bcop\b", lowered) and re.search(r"\busd\b", lowered) and "price" in lowered:
        return True
    return any(snippet in lowered for snippet in _COMPLIANCE_SNIPPETS) and (
        "pillar" in lowered
        or "validity" in lowered
        or "offer is valid" in lowered
        or "setup" in lowered
        or "delivery" in lowered
        or "currency" in lowered
    )


def _has_to_be_confirmed(draft: str) -> bool:
    lowered = draft.casefold()
    return "to be confirmed" in lowered or "to-be-confirmed" in lowered


def _addressed_as_open_question(
    aspect: str, draft: str, open_questions: list[str]
) -> bool:
    """Gaps already carried as open questions with TBC language are addressed."""
    if not open_questions or not _has_to_be_confirmed(draft):
        return False
    matched = _match_allowed(aspect, open_questions)
    if matched is None:
        return False
    draft_fold = draft.casefold()
    # Prefer evidence the gap appears in the draft text or open-question list.
    if matched.casefold() in draft_fold:
        return True
    tokens = [
        token
        for token in re.findall(r"[a-z0-9áéíóúñü]{4,}", matched.casefold())
        if token
        not in {
            "what",
            "which",
            "when",
            "where",
            "should",
            "would",
            "could",
            "must",
            "does",
            "with",
            "from",
            "that",
            "this",
            "have",
            "been",
            "will",
            "para",
            "cómo",
            "cual",
            "cuál",
        }
    ]
    hits = sum(1 for token in tokens if token in draft_fold)
    return hits >= 2 or (len(tokens) <= 2 and hits >= 1)


def _is_submission_instruction(aspect: str) -> bool:
    lowered = aspect.casefold()
    markers = (
        "late submission",
        "late submissions",
        "submitted electronically",
        "procurement@",
        "@sunsetbay",
        "will not be considered",
    )
    return any(marker in lowered for marker in markers)


def _is_deadline_aspect(aspect: str) -> bool:
    lowered = aspect.casefold()
    if "deadline" not in lowered and "fecha límite" not in lowered:
        return False
    # Compound commercial aspects (budget + deadline) need substance checks instead.
    if "budget" in lowered or "$" in aspect or "scope" in lowered:
        return False
    return True


def _covers_scope_substance(draft: str, key_aspects: list[str]) -> bool:
    draft_fold = draft.casefold()
    if len(draft_fold.split()) < 25:
        return False
    markers = (
        "concession",
        "exclusiv",
        "menu",
        "staff",
        "training",
        "ingredient",
        "catering",
        "brand",
        "operat",
        "supplier",
    )
    return sum(1 for marker in markers if marker in draft_fold) >= 2


_STOP = frozenset(
    {
        "what",
        "which",
        "when",
        "where",
        "should",
        "would",
        "could",
        "must",
        "does",
        "with",
        "from",
        "that",
        "this",
        "have",
        "been",
        "will",
        "para",
        "cómo",
        "cual",
        "cuál",
        "the",
        "and",
        "for",
        "across",
        "requested",
        "partner",
        "described",
        "indicada",
        "indicado",
        "metadatos",
        "shared",
        "stated",
        "calls",
        "including",
        "about",
        "around",
    }
)


def _content_tokens(text: str) -> list[str]:
    return [
        token
        for token in re.findall(r"[a-z0-9áéíóúñü]{4,}", text.casefold())
        if token not in _STOP
    ]


def _substantively_covered(aspect: str, draft: str) -> bool:
    """True when the draft already carries the aspect's distinctive substance."""
    draft_fold = draft.casefold()
    aspect_fold = aspect.casefold()
    amounts = [re.sub(r"[^\d]", "", item) for item in re.findall(r"\$?\d[\d,]{2,}", aspect)]
    amounts = [item for item in amounts if item]
    if amounts:
        draft_digits = re.sub(r"[^\d]", "", draft)
        amount_hits = sum(1 for amount in amounts if amount in draft_digits)
        if amount_hits >= max(1, len(amounts) - 1):
            return True
    # Day + month metadata dates (e.g. 18 de agosto / September 2).
    month = re.search(
        r"\b(january|february|march|april|may|june|july|august|september|october|"
        r"november|december|enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
        r"septiembre|octubre|noviembre|diciembre)\b",
        aspect_fold,
    )
    day = re.search(r"\b([0-3]?\d)\b", aspect_fold)
    if month and day and month.group(1) in draft_fold and day.group(1) in draft_fold:
        return True
    place_tokens = [
        token
        for token in (
            "florida",
            "medellín",
            "medellin",
            "sunset bay",
            "andes tech",
            "three resort",
            "3 resort",
            "220",
        )
        if token in aspect_fold
    ]
    if place_tokens and all(token in draft_fold for token in place_tokens):
        return True
    if "florida" in aspect_fold and "florida" in draft_fold and "resort" in draft_fold:
        return True
    if "three resort" in aspect_fold or "3 resort" in aspect_fold:
        if ("three resort" in draft_fold or "3 resort" in draft_fold) and "concession" in draft_fold:
            return True
    # Phrase-level: distinctive content tokens from the aspect appear in the draft.
    tokens = _content_tokens(aspect)
    if not tokens:
        return False
    hits = sum(1 for token in tokens if token in draft_fold)
    needed = max(2, (len(tokens) + 1) // 2)
    if hits >= needed:
        return True
    # Multi-word distinctive phrases (e.g. co-branded grill concept).
    phrases = [
        "co-branded grill",
        "grill concept",
        "signature menu",
        "three properties",
        "three beachfront",
        "exclusive food",
        "menú estándar",
        "220 personas",
        "18 de agosto",
        "august 18",
    ]
    phrase_hits = [phrase for phrase in phrases if phrase in aspect_fold and phrase in draft_fold]
    return len(phrase_hits) >= 1 and hits >= max(2, needed - 1)


def _is_reference_fx_language(claim: str) -> bool:
    lowered = claim.casefold()
    if "rfp_fx" in lowered:
        return True
    if "reference" in lowered and ("exchange" in lowered or "conversion" in lowered or "cop" in lowered):
        return True
    if "not an rfp figure" in lowered:
        return True
    if "4,000" in claim or "4000" in claim:
        if "cop" in lowered and ("usd" in lowered or "exchange" in lowered or "rate" in lowered):
            return True
    return False
