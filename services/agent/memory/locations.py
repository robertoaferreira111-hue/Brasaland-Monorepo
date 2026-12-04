"""The 14 Brasaland restaurants from root CONTEXT.md.

City names are not restaurants. Telemetry ids such as loc_co_01 are not labels.
"""

from __future__ import annotations

import unicodedata

CANONICAL_LOCATIONS = (
    "Brasaland El Poblado",
    "Brasaland Laureles",
    "Brasaland Envigado",
    "Brasaland Sabaneta",
    "Brasaland Usaquén",
    "Brasaland Chapinero",
    "Brasaland Zona Rosa",
    "Brasaland Granada",
    "Brasaland Ciudad Jardín",
    "Brasaland Unicentro",
    "Brasaland Brickell",
    "Brasaland Coral Gables",
    "Brasaland Downtown",
    "Brasaland International Drive",
)

_CITIES = frozenset({"medellin", "bogota", "cali", "miami", "orlando"})


class LocationError(ValueError):
    """A location label cannot be stored."""

    def __init__(self, reason: str, label: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.label = label


class AmbiguousLocation(LocationError):
    def __init__(self, label: str) -> None:
        super().__init__("ambiguous_location", label)


class UnknownLocation(LocationError):
    def __init__(self, label: str) -> None:
        super().__init__("unknown_location", label)


def fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.strip())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.casefold().split())


def resolve_location(label: str) -> str:
    """Return the canonical restaurant label, or raise."""
    if not isinstance(label, str) or not label.strip():
        raise UnknownLocation(label if isinstance(label, str) else "")
    folded = fold(label)
    if folded in _CITIES:
        raise AmbiguousLocation(label)
    by_full = {fold(name): name for name in CANONICAL_LOCATIONS}
    if folded in by_full:
        return by_full[folded]
    sites: dict[str, list[str]] = {}
    for name in CANONICAL_LOCATIONS:
        site = fold(name.removeprefix("Brasaland "))
        sites.setdefault(site, []).append(name)
    matches = sites.get(folded, [])
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise AmbiguousLocation(label)
    raise UnknownLocation(label)


def fold_message(value: str) -> str:
    """Fold a free-form message and replace punctuation with spaces."""
    folded = fold(value)
    cleaned: list[str] = []
    for ch in folded:
        if ch.isalnum() or ch.isspace():
            cleaned.append(ch)
        else:
            cleaned.append(" ")
    return " ".join("".join(cleaned).split())


def _contains_phrase(haystack: str, phrase: str) -> bool:
    padded = f" {haystack} "
    target = f" {phrase} "
    return target in padded


def detect_location_in_message(message: str) -> str | None:
    """Return one canonical restaurant when the message names exactly one.

    City-only wording, unknown labels, and messages that name two restaurants
    return None. No location is guessed.
    """
    if not isinstance(message, str) or not message.strip():
        return None
    folded = fold_message(message)
    hits: list[str] = []
    for name in CANONICAL_LOCATIONS:
        site = fold_message(name.removeprefix("Brasaland "))
        full = fold_message(name)
        if _contains_phrase(folded, full) or _contains_phrase(folded, site):
            hits.append(name)
    unique = list(dict.fromkeys(hits))
    if len(unique) == 1:
        return unique[0]
    return None
