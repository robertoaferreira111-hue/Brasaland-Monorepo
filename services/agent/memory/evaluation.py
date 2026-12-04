"""Parse the single generate_answer payload. The model text is untrusted."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from services.agent.memory.locations import CANONICAL_LOCATIONS

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)
_SPANISH = re.compile(
    r"[¿¡áéíóúñÁÉÍÓÚÑ]|\b(entrega|cierra|gracias|proveedor|horario|recuerda|"
    r"debo|verduras|miércoles|miercoles|fin de semana)\b",
    re.I,
)
_ACTIONS = frozenset(
    {"none", "propose", "propose_memory", "approve", "reject", "edit", "ambiguous", "discard"}
)


@dataclass(frozen=True)
class ModelEvaluation:
    answer: str
    memory_action: str
    proposal: dict | None
    claimed_proposal_id: str | None


def parse_model_output(raw: str) -> ModelEvaluation:
    """Return the manager answer and the claimed memory action."""
    text = raw.strip()
    payload = _json_object(text)
    if payload is None:
        return ModelEvaluation(text, "none", None, None)
    answer = payload.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return ModelEvaluation(text, "none", None, None)
    action = str(payload.get("memory_action") or "none").strip().casefold()
    if action not in _ACTIONS:
        action = "none"
    if action == "propose_memory":
        action = "propose"
    proposal = payload.get("proposal")
    if not isinstance(proposal, dict):
        proposal = None
    claimed = payload.get("proposal_id")
    if claimed is None and isinstance(proposal, dict):
        claimed = proposal.get("proposal_id")
    claimed_id = str(claimed) if isinstance(claimed, str) and claimed.strip() else None
    return ModelEvaluation(answer.strip(), action, proposal, claimed_id)


def interaction_language(question: str) -> str:
    sample = question
    for name in (*CANONICAL_LOCATIONS, "Medellín", "Bogotá", "Medellin", "Bogota"):
        sample = re.sub(re.escape(name), " ", sample, flags=re.I)
    if _SPANISH.search(sample):
        return "es"
    return "en"


def confirmation(language: str, location: str, fact: str) -> str:
    if language == "es":
        return f"¿Debo recordar esto para {location}? {fact}"
    return f"Should I remember this for {location}? {fact}"


def location_question(language: str) -> str:
    if language == "es":
        return "¿En cuál restaurante Brasaland debo guardar esto?"
    return "Which Brasaland restaurant should I remember this for?"


def clarification(language: str) -> str:
    if language == "es":
        return "¿Debo recordar esa propuesta, rechazarla o editarla?"
    return "Should I remember that proposal, reject it, or edit it?"


def _json_object(text: str) -> dict | None:
    cleaned = _FENCE.sub("", text).strip()
    if not cleaned.startswith("{"):
        return None
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload
