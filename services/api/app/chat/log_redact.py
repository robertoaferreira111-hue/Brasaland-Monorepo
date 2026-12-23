"""Keep JWT query values out of application and server logs."""

from __future__ import annotations

import logging
import re
import sys

_TOKEN_QUERY = re.compile(r"([?&]token=)[^&\s]+", re.I)


def redact_token(value: str) -> str:
    return _TOKEN_QUERY.sub(r"\1[redacted]", value)


class TokenRedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_token(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    key: redact_token(val) if isinstance(val, str) else val
                    for key, val in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_token(arg) if isinstance(arg, str) else arg for arg in record.args
                )
        return True


def _restore_uvicorn_logging() -> None:
    """Prefect raises uvicorn loggers to WARNING and drops their handlers."""
    uvicorn_logger = logging.getLogger("uvicorn")
    error_logger = logging.getLogger("uvicorn.error")
    access_logger = logging.getLogger("uvicorn.access")
    uvicorn_logger.setLevel(logging.INFO)
    error_logger.setLevel(logging.INFO)
    access_logger.setLevel(logging.INFO)
    uvicorn_logger.propagate = False
    if not uvicorn_logger.handlers:
        uvicorn_logger.addHandler(logging.StreamHandler())
    if not error_logger.handlers:
        error_logger.addHandler(logging.StreamHandler())
    error_logger.propagate = False
    if not access_logger.handlers:
        access_logger.addHandler(logging.StreamHandler(sys.stdout))
    access_logger.propagate = False


def install_token_redact_filter() -> None:
    _restore_uvicorn_logging()
    token_filter = TokenRedactFilter()
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "brasaland.chat", "brasaland.api"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, TokenRedactFilter) for item in logger.filters):
            logger.addFilter(token_filter)
