"""MarkItDown wrapper — convert uploaded PDF to a Markdown artifact.

The Markdown file is the only document body later phases may send to an LLM.
Empty or unreadable conversion raises ``ConversionError`` so the runner can
surface ``pipeline_error`` instead of leaving a silent empty file.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from markitdown import MarkItDown

from .storage import absolute_pdf_path, repo_root


class ConversionError(RuntimeError):
    """PDF could not be converted to usable Markdown text."""


_RELATIVE_MD_DIR = Path("data") / "raw" / "rfp"
_MIN_CHARS = 40


def relative_markdown_path(ticket_id: UUID) -> str:
    return (_RELATIVE_MD_DIR / f"{ticket_id}.md").as_posix()


def absolute_markdown_path(ticket_id: UUID) -> Path:
    return repo_root() / relative_markdown_path(ticket_id)


def convert_pdf_to_markdown(
    pdf_path: Path,
    output_path: Path,
) -> Path:
    """Write Markdown for ``pdf_path`` to ``output_path`` and return that path."""
    if not pdf_path.is_file():
        raise ConversionError(f"PDF missing at {pdf_path}")
    try:
        result = MarkItDown().convert(str(pdf_path))
    except Exception as exc:  # noqa: BLE001 — library raises varied types
        raise ConversionError(f"MarkItDown failed: {exc}") from exc

    text = (getattr(result, "text_content", None) or "").strip()
    if len(text) < _MIN_CHARS:
        raise ConversionError(
            "Conversion produced empty or unreadable Markdown "
            f"(length={len(text)}; likely scanned/image PDF with no text layer)"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(text + "\n", encoding="utf-8")
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise ConversionError(f"Failed to write Markdown artifact at {output_path}")
    return output_path


def convert_ticket_pdf(ticket_id: UUID, *, pdf_path: Path | None = None) -> str:
    """Convert the ticket PDF and return the repo-relative Markdown path."""
    source = pdf_path or absolute_pdf_path(ticket_id)
    target = absolute_markdown_path(ticket_id)
    convert_pdf_to_markdown(source, target)
    return relative_markdown_path(ticket_id)
