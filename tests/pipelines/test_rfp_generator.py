"""README-named generator suite entrypoint.

The Part 2 reference README lists ``tests/pipelines/test_rfp_generator.py``.
Full generator coverage lives in ``test_rfp_response_drafts.py``; this file
re-exports the success paths so that README path is discoverable.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_DRAFTS = Path(__file__).with_name("test_rfp_response_drafts.py")
_SPEC = importlib.util.spec_from_file_location("rfp_response_drafts_suite", _DRAFTS)
assert _SPEC and _SPEC.loader
_DRAFTS_MOD = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_DRAFTS_MOD)


@pytest.mark.parametrize(
    "name",
    [
        "test_each_department_generator_succeeds_with_its_own_focus",
        "test_feedback_for_generator_is_in_the_prompt",
    ],
)
def test_readme_generator_entrypoint(name: str) -> None:
    getattr(_DRAFTS_MOD, name)()
