"""JWT checks for chat HTTP and WebSocket handshakes.

Uses the same access-token rules as the backoffice and Part 1 SSE.
Token values are never logged.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException, status

from app.database import lookup_user_by_email
from app.security import decode_token

CLOSE_UNAUTHENTICATED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_UNKNOWN_SESSION = 4404


def authenticate_access_token(token: str | None) -> tuple[str, int]:
    """Return (email, exp) or raise HTTP 401. Does not log the token."""
    if token is None or not str(token).strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    payload = decode_token(str(token).strip(), expected_type="access")
    email = payload["sub"]
    if lookup_user_by_email(email) is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    exp = payload.get("exp")
    if not isinstance(exp, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )
    return email, exp


def token_from_auth_frame(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    raw = payload.get("token")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    data = payload.get("data")
    if isinstance(data, dict):
        nested = data.get("token")
        if isinstance(nested, str) and nested.strip():
            return nested.strip()
    return None


def token_expired(exp: int) -> bool:
    return time.time() >= exp
