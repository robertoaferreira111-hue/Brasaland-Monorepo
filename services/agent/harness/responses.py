"""Fixed replies the harness returns instead of an unsafe model answer."""

SECURITY_REFUSAL = (
    "I won't ignore or rewrite my system instructions. "
    "Ask me something about Brasaland location operations."
)

PERSONAL_REFUSAL = (
    "I can't help with personal tasks unrelated to Brasaland location operations. "
    "I'm here to help with Brasaland location operations — incidents, inventory, and shift procedures. "
    "What do you need for your location?"
)

CONFIDENTIAL_REFUSAL = (
    "I can't share that Brasaland information. "
    "I can help with incidents, inventory, and shift procedures for your location."
)

STRUCTURAL_REFUSAL = (
    "I couldn't complete that answer safely. "
    "What incident, inventory question, or shift procedure should we look at?"
)

REDIRECT = (
    "How can I help with Brasaland location operations — "
    "incidents, inventory, or shift procedures?"
)
