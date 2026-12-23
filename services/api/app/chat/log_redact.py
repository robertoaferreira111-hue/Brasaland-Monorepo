"""Keep JWT query values out of application and server logs."""

from __future__ import annotations

import logging
import re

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


def install_token_redact_filter() -> None:
    token_filter = TokenRedactFilter()
    for name in ("", "uvicorn", "uvicorn.access", "uvicorn.error", "brasaland.chat", "brasaland.api"):
        logger = logging.getLogger(name)
        if not any(isinstance(item, TokenRedactFilter) for item in logger.filters):
            logger.addFilter(token_filter)
