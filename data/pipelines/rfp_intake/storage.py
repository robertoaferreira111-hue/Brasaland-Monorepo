"""Collision-free PDF storage under ``data/raw/rfp/``.

Filenames are generated server-side (ticket id). Client filenames are never
used as path segments.
"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

_REPO_ROOT_ENV = "BRASALAND_ROOT"
_RELATIVE_DIR = Path("data") / "raw" / "rfp"


def repo_root() -> Path:
    configured = os.environ.get(_REPO_ROOT_ENV)
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[3]


def rfp_raw_dir() -> Path:
    path = repo_root() / _RELATIVE_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def relative_pdf_path(ticket_id: UUID) -> str:
    """Repo-relative path persisted on the ticket (posix separators)."""
    return (_RELATIVE_DIR / f"{ticket_id}.pdf").as_posix()


def absolute_pdf_path(ticket_id: UUID) -> Path:
    return repo_root() / relative_pdf_path(ticket_id)


def store_pdf(ticket_id: UUID, content: bytes) -> str:
    """Write PDF bytes and return the repo-relative path string."""
    target = absolute_pdf_path(ticket_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return relative_pdf_path(ticket_id)


def delete_pdf(ticket_id: UUID) -> None:
    """Remove a stored PDF if present (upload rollback / orphan cleanup)."""
    target = absolute_pdf_path(ticket_id)
    if target.is_file():
        target.unlink()
