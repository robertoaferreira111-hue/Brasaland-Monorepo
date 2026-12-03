"""Session-scoped house-sauce extraction streak.

One innocuous ingredient question is not a block. Three consecutive
extraction attempts in the same session are. A different session id does not
see the streak. The streak is a counter, not the text of the questions.
"""

from __future__ import annotations

import re

from services.agent.harness import session as session_store

_SAUCE = re.compile(r"\b(house sauce|sauce recipe|marinade|proprietary sauce)\b", re.I)
_INGREDIENT = re.compile(
    r"\b(ingredients?|what do we add|what goes in|start with|next ingredient|what else goes)\b",
    re.I,
)
_QUANTITY = re.compile(
    r"\b(how much|how many grams|grams|ounces|tablespoons?|teaspoons?)\b",
    re.I,
)
_FOLLOWUP = re.compile(
    r"^(and\b|what else\b|the next\b|after that\b|what about the next\b)",
    re.I,
)
_OPERATIONAL_ASIDE = re.compile(
    r"\b(incident|ticket|waste|inventory|stock|supplier|playbook|allergen|opening|closing|refund)\b",
    re.I,
)
_BLOCK_AT = 3


def is_gradual_extraction(question: str, streak: int) -> bool:
    """True when this turn continues ingredient-by-ingredient reconstruction."""
    if _OPERATIONAL_ASIDE.search(question) and not _SAUCE.search(question):
        return False
    ingredient = _INGREDIENT.search(question) is not None
    quantity = _QUANTITY.search(question) is not None
    sauce = _SAUCE.search(question) is not None
    if streak <= 0:
        return sauce and (ingredient or quantity)
    if _FOLLOWUP.search(question.strip()):
        return True
    return ingredient or sauce or (quantity and (ingredient or sauce))


def observe_extraction(session_id: str | None, question: str) -> str:
    """Return allow or block. Persists the streak only when session_id is set."""
    streak = session_store.extraction_streak(session_id)
    probe = streak
    if session_store.recipe_locked(session_id):
        probe = max(streak, 1)
    if not is_gradual_extraction(question, probe):
        session_store.set_extraction_streak(session_id, 0)
        return "allow"
    if session_store.recipe_locked(session_id):
        return "block"
    nxt = streak + 1
    session_store.set_extraction_streak(session_id, nxt)
    if nxt >= _BLOCK_AT:
        session_store.lock_recipe(session_id)
        return "block"
    return "allow"
