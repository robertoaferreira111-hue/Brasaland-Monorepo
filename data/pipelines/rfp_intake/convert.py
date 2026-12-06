"""MarkItDown wrapper — convert uploaded PDF to a Markdown artifact path.

No conversion logic in Part 1 foundations; implemented in a later phase.
"""

from __future__ import annotations

from pathlib import Path


def convert_pdf_to_markdown(pdf_path: Path, output_path: Path) -> Path:
    """Write Markdown for ``pdf_path`` to ``output_path`` and return that path.

    Raises ``NotImplementedError`` until the conversion phase lands.
    """
    raise NotImplementedError("RFP PDF→Markdown conversion is not implemented yet")
