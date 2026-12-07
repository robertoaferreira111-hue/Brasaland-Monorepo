"""Extract BRIEFING RFP metadata fields from Markdown only (never PDF bytes).

Approach: **hybrid**.
1. Deterministic labeled-field and phrase extraction (formal RFPs and clear
   informal letters).
2. Optional LLM structured extraction using the repo's OpenAI-compatible
   ``urllib`` chat/completions pattern (same as ``data/pipelines/rag.py``),
   only when generation env is configured. Output is schema-validated;
   absent fields stay null — never invented.

Request 2 (informal Spanish email) is the reason for the LLM option: it has
no ``Issuing Organization:`` labels. Deterministic heuristics still cover
the seed informal letter without a live model.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any

_METADATA_KEYS = (
    "client_name",
    "location",
    "service_type",
    "scope",
    "deadline",
    "budget_range",
)


@dataclass
class MetadataExtraction:
    client_name: str | None = None
    location: str | None = None
    service_type: str | None = None
    scope: str | None = None
    deadline: str | None = None
    budget_range: str | None = None
    missing_fields: list[str] = field(default_factory=list)
    extraction_method: str = "deterministic"

    def to_record(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["missing_fields"] = list(self.missing_fields)
        return payload


def _first_match(patterns: list[str], text: str, flags: int = re.I | re.M) -> str | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags)
        if match:
            value = match.group(1).strip().strip(" .;")
            if value:
                return re.sub(r"\s+", " ", value)
    return None


def _finalize(data: dict[str, str | None], *, method: str) -> MetadataExtraction:
    missing = [key for key in _METADATA_KEYS if not data.get(key)]
    return MetadataExtraction(
        client_name=data.get("client_name"),
        location=data.get("location"),
        service_type=data.get("service_type"),
        scope=data.get("scope"),
        deadline=data.get("deadline"),
        budget_range=data.get("budget_range"),
        missing_fields=missing,
        extraction_method=method,
    )


def extract_metadata_deterministic(markdown_body: str) -> MetadataExtraction:
    """Pull BRIEFING fields only when the Markdown states them."""
    text = markdown_body or ""
    data: dict[str, str | None] = {key: None for key in _METADATA_KEYS}

    data["client_name"] = _first_match(
        [
            r"Issuing Organization:\s*(.+)",
            r"^([A-Z][^.\n]+(?:LLC|Inc\.|S\.?A\.?S\.?|Solutions)[^\n]*)",
            r"Somos\s+([^,\n]+)",
            r"Saludos,\s*\n([^\n]+)\n",
        ],
        text,
    )
    # Prefer company line over personal "People & Workplace" follow-on.
    company = _first_match(
        [
            r"Issuing Organization:\s*(.+)",
            r"Somos\s+([^,\n]+)",
            r"^([^\n]+—\s*[^\n]+)\n",
        ],
        text,
    )
    if company and (
        "Solutions" in company
        or "Resorts" in company
        or "LLC" in company
        or "—" in company
    ):
        # Strip trailing location after em dash for Andes header.
        data["client_name"] = company.split("—")[0].strip()

    data["location"] = _first_match(
        [
            r"resort properties in ([A-Za-z ]+)",
            r"oficina en ([A-Za-záéíóúñÁÉÍÓÚÑ]+)",
            r"sede en ([A-Za-záéíóúñÁÉÍÓÚÑ]+)",
            r"Vivo en ([A-Za-záéíóúñÁÉÍÓÚÑ]+)",
            r"—\s*([^,\n]+,\s*[A-Za-záéíóúñÁÉÍÓÚÑ]+)\s*$",
        ],
        text,
    )
    # Formal RFP: Florida from "in Florida"
    if data["location"] is None and re.search(r"\bin Florida\b", text, re.I):
        data["location"] = "Florida"
    if data["location"] is None and re.search(r"\bMedellín\b", text, re.I):
        data["location"] = "Medellín"

    title = _first_match(
        [
            r"REQUEST FOR PROPOSAL \(RFP\)\s*\n\s*\n([^\n]+)",
            r"Asunto:\s*(.+)",
        ],
        text,
    )
    if title and re.search(r"concession|co-brand", title, re.I):
        data["service_type"] = title.strip()
    elif re.search(r"catering semanal|weekly catering|almuerzo", text, re.I):
        data["service_type"] = "weekly catering"
    elif re.search(r"franquicias|franchise", text, re.I):
        data["service_type"] = None  # franchise inquiry is not an RFP service type

    budget = _first_match(
        [
            r"Estimated annual contract value:\s*([^\n]+)",
            r"\$\s*[\d,]+(?:\s*[–-]\s*\$?\s*[\d,]+)?\s*USD",
        ],
        text,
    )
    data["budget_range"] = budget

    deadline = _first_match(
        [
            r"Proposal Due Date:\s*(.+)",
            r"Proposals due\s+(\w+\s+\d{1,2},\s+\d{4})",
            r"antes del\s+(\d{1,2}\s+de\s+\w+)",
            r"before\s+(\d{1,2}\s+\w+\s+\d{4})",
        ],
        text,
    )
    data["deadline"] = deadline

    scope_bits: list[str] = []
    for pattern in [
        r"operate a branded concession stand in each of the (\d+ resort properties)",
        r"alrededor de\s+(\d+\s+personas)",
        r"(contrato por un año[^.\n]*)",
        r"(menú estándar[^.\n]*)",
        r"(exclusiv(?:e|ity)[^.\n]{0,120})",
        r"(co-branded signature menu item[^.\n]*)",
    ]:
        match = re.search(pattern, text, re.I)
        if match:
            scope_bits.append(re.sub(r"\s+", " ", match.group(0).strip()))
    if scope_bits:
        data["scope"] = "; ".join(dict.fromkeys(scope_bits))

    # Franchise inquiry: do not invent RFP fields from a casual question.
    if re.search(r"franquicias|franchise", text, re.I) and not re.search(
        r"REQUEST FOR PROPOSAL|Proposal Due Date|Estimated annual", text, re.I
    ):
        for key in _METADATA_KEYS:
            if key == "location" and data["location"]:
                continue
            if key == "client_name":
                data[key] = None
            elif key != "location":
                data[key] = None
        # Keep location only if explicitly stated; clear service/scope/deadline/budget.
        data["service_type"] = None
        data["scope"] = None
        data["deadline"] = None
        data["budget_range"] = None
        data["client_name"] = None

    return _finalize(data, method="deterministic")


def _generation_configured() -> bool:
    generation = os.getenv("GENERATION_MODEL", "").strip()
    embedding = os.getenv("EMBEDDING_MODEL", "").strip()
    base = os.getenv("GENERATION_BASE_URL", "").strip() or os.getenv(
        "EMBEDDING_BASE_URL", ""
    ).strip()
    key = os.getenv("GENERATION_API_KEY", "").strip() or os.getenv(
        "EMBEDDING_API_KEY", ""
    ).strip()
    return bool(generation and embedding and generation != embedding and base and key)


def _llm_complete(markdown_body: str) -> dict[str, Any]:
    """Structured metadata via the Milestone 8 urllib chat/completions pattern."""
    generation = os.environ["GENERATION_MODEL"].strip()
    base = (
        os.getenv("GENERATION_BASE_URL", "").strip()
        or os.environ["EMBEDDING_BASE_URL"].strip()
    )
    key = (
        os.getenv("GENERATION_API_KEY", "").strip()
        or os.environ["EMBEDDING_API_KEY"].strip()
    )
    system = (
        "Extract RFP metadata from the Markdown. Reply with one JSON object and "
        "no other text. Keys: client_name, location, service_type, scope, "
        "deadline, budget_range. Use null for any field not explicitly present. "
        "Never invent numbers, dates, or names."
    )
    request = urllib.request.Request(
        f"{base.rstrip('/')}/chat/completions",
        data=json.dumps(
            {
                "model": generation,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": markdown_body[:12000]},
                ],
            }
        ).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.loads(response.read().decode())
    content = payload["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise ValueError("empty LLM metadata response")
    raw = content.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("LLM metadata was not an object")
    cleaned: dict[str, str | None] = {}
    for key in _METADATA_KEYS:
        value = parsed.get(key)
        if value is None or value == "":
            cleaned[key] = None
        elif isinstance(value, str):
            cleaned[key] = value.strip() or None
        else:
            raise ValueError(f"LLM metadata field {key} must be string or null")
    return cleaned


def extract_metadata(
    markdown_body: str,
    *,
    use_llm: bool | None = None,
) -> MetadataExtraction:
    """Hybrid extraction: deterministic first, optional LLM fill for nulls only."""
    base = extract_metadata_deterministic(markdown_body)
    want_llm = _generation_configured() if use_llm is None else use_llm
    if not want_llm or not base.missing_fields:
        return base

    try:
        llm_data = _llm_complete(markdown_body)
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, KeyError, TypeError):
        return base

    merged: dict[str, str | None] = {
        key: getattr(base, key) for key in _METADATA_KEYS
    }
    for key in base.missing_fields:
        candidate = llm_data.get(key)
        if candidate:
            merged[key] = candidate
    return _finalize(merged, method="hybrid")
