"""Server-side verification transitions.

Approval stays `unverified`. A higher status is a separate call. An incident id
never satisfies either check. The agent graph does not import this module.
"""

from __future__ import annotations

import re
from pathlib import Path

from services.agent.memory.models import InvalidMemory
from services.agent.tools.ticket_lookup import normalize_incident_id

AUTHORITATIVE_MANUALS = {
    "loyalty-program": "brasaland-loyalty-program.en.md",
    "waste-protocol": "brasaland-waste-protocol.en.md",
    "menu-allergens": "brasaland-menu-allergens.en.md",
    "supplier-ordering": "brasaland-supplier-ordering.en.md",
}
AUTHORIZED_VERIFICATION_PROCESS = "authoritative_manual_reconfirmation"
_MANUAL_REF = re.compile(r"^manual:([a-z0-9-]+)$")
_ROOT = Path(__file__).resolve().parents[3]
_MANUAL_DIR = _ROOT / "docs" / "company-knowledge-base"


def manual_reference(source_document: str, fact_text: str) -> str:
    """Return `manual:<document>` when that file states the fact."""
    if not isinstance(source_document, str) or normalize_incident_id(source_document):
        raise InvalidMemory("incident_id")
    filename = AUTHORITATIVE_MANUALS.get(source_document.strip())
    if filename is None:
        raise InvalidMemory("source_document")
    path = _MANUAL_DIR / filename
    if not path.is_file():
        raise InvalidMemory("source_document")
    if _compact(fact_text) not in _compact(path.read_text(encoding="utf-8")):
        raise InvalidMemory("source_support")
    return f"manual:{source_document.strip()}"


def cited_manual(verification_ref: str | None) -> str:
    if not isinstance(verification_ref, str):
        raise InvalidMemory("verification_ref")
    match = _MANUAL_REF.fullmatch(verification_ref.strip())
    if match is None or match.group(1) not in AUTHORITATIVE_MANUALS:
        raise InvalidMemory("verification_ref")
    return match.group(1)


def require_reconfirmation(process: str | None) -> str:
    if process != AUTHORIZED_VERIFICATION_PROCESS:
        raise InvalidMemory("verification_process")
    return process


def _compact(value: str) -> str:
    return " ".join(value.split())
