"""Canonical Brasaland restaurant names used as chat location_id values.

The 14 names are the favorite-location list in root CONTEXT.md and
uis/website/lib/brasaPoints.ts. Telemetry loc_* ids are not a registry.
Incident COL-/FLA- ids have no mapping to those restaurant names.
This module does not import services.agent, which the production image omits.
"""

from __future__ import annotations

CANONICAL_LOCATION_IDS = (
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

_ALLOWED = frozenset(CANONICAL_LOCATION_IDS)


def require_location_id(value: str) -> str:
    """Return the canonical restaurant name, or raise ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("location_id is required")
    location_id = value.strip()
    if location_id not in _ALLOWED:
        raise ValueError("location_id is not a Brasaland restaurant")
    return location_id
