"""Language of a Part 2 proposal section.

BRIEFING §5 phrases, the guideline checks, and the readability metrics are
English. Every generator uses ``PROPOSAL_LANGUAGE_INSTRUCTION``. Change that
text here to change the instruction for all four departments.
"""

from __future__ import annotations

PROPOSAL_LANGUAGE = "English"

PROPOSAL_LANGUAGE_INSTRUCTION = (
    "Write the proposal section in English, even when the RFP is in another "
    "language. Keep client names and proper nouns exactly as they appear in "
    "the handoff. English is required because the brand-pillar phrases, the "
    "guideline checks, and the readability metrics are English."
)
