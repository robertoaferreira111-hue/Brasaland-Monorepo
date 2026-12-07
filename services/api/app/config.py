"""Environment-backed settings for password reset and email delivery."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

API_ROOT = Path(__file__).resolve().parents[1]


def _repo_root() -> Path:
    configured = os.environ.get("BRASALAND_ROOT")
    if configured:
        return Path(configured)
    here = Path(__file__).resolve()
    if len(here.parents) > 3:
        return here.parents[3]
    return API_ROOT


REPO_ROOT = _repo_root()


def _load_env_files() -> None:
    """Load secrets without overriding already-exported process env vars."""
    candidates = (
        REPO_ROOT / ".env" / "local",
        REPO_ROOT / ".env",
        API_ROOT / ".env",
    )
    for path in candidates:
        if path.is_file():
            load_dotenv(path, override=False)


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    reset_token_expire_minutes: int
    frontend_url: str
    resend_api_key: str | None
    sendgrid_api_key: str | None
    email_from: str
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    database_url: str | None = None
    min_password_length: int = 8
    # RFP PDF upload limit (bytes). Override with RFP_MAX_UPLOAD_BYTES.
    rfp_max_upload_bytes: int = 10_485_760
    # Analyzing tickets with no pipeline_error older than this → stalled on GET.
    rfp_stall_threshold_seconds: int = 900

    @property
    def email_provider(self) -> str | None:
        if self.resend_api_key:
            return "resend"
        if self.sendgrid_api_key:
            return "sendgrid"
        return None


@lru_cache
def get_settings() -> Settings:
    _load_env_files()
    reset_minutes = _int_env("RESET_TOKEN_EXPIRE_MINUTES", 30)
    if reset_minutes < 15 or reset_minutes > 60:
        raise ValueError(
            "RESET_TOKEN_EXPIRE_MINUTES must be between 15 and 60 (assignment window)"
        )
    return Settings(
        reset_token_expire_minutes=reset_minutes,
        frontend_url=os.getenv("FRONTEND_URL", "http://localhost:3001").rstrip("/"),
        resend_api_key=os.getenv("RESEND_API_KEY") or None,
        sendgrid_api_key=os.getenv("SENDGRID_API_KEY") or None,
        email_from=os.getenv("EMAIL_FROM", "Brasaland <onboarding@resend.dev>"),
        supabase_url=os.getenv("SUPABASE_URL") or None,
        supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY") or None,
        database_url=os.getenv("DATABASE_URL") or None,
        rfp_max_upload_bytes=_int_env("RFP_MAX_UPLOAD_BYTES", 10_485_760),
        rfp_stall_threshold_seconds=_int_env("RFP_STALL_THRESHOLD_SECONDS", 900),
    )


def clear_settings_cache() -> None:
    get_settings.cache_clear()
