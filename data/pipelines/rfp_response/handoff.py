"""Build the Part 1 text used as the source of truth for a ticket.

Figures are banned when absent from the RFP document, not when absent from
one department's extract. Callers that check figures pass the ticket-wide
text from ``ticket_part1_text``.
"""

from __future__ import annotations

import json
from typing import Any

from data.pipelines.rfp_intake.models import DepartmentSection, RfpMetadata


def ticket_part1_text(
    *,
    meta: RfpMetadata | None,
    sections: list[DepartmentSection],
    payload: dict[str, Any] | None,
) -> str:
    """Concatenate metadata, every department extract, and the synthesizer payload."""
    parts: list[str] = []
    if meta is not None:
        parts.extend(
            [
                meta.client_name or "",
                meta.location or "",
                meta.service_type or "",
                meta.scope or "",
                meta.deadline or "",
                meta.budget_range or "",
                "\n".join(str(item) for item in (meta.departments_needed or [])),
            ]
        )
    for section in sections:
        parts.append(section.department_id)
        parts.append(section.prompt_context or "")
        parts.append(section.suggested_contact_role or "")
        parts.extend(str(item) for item in (section.key_aspects or []))
        parts.extend(str(item) for item in (section.open_questions or []))
    if payload:
        parts.append(json.dumps(payload, ensure_ascii=False, default=str))
    return "\n".join(parts)
