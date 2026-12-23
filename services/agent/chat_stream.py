"""Chat-only streaming flag and answer extraction.

POST /agent/query never sets this flag, so generate_answer and complete_turn
keep their non-streaming path.
"""

from __future__ import annotations

import contextvars
from typing import Iterator

_CHAT_STREAM = contextvars.ContextVar("brasaland_chat_stream", default=False)
_STREAM_HANDLE: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "brasaland_chat_stream_handle", default=None
)
_CANCEL_EVENT: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "brasaland_chat_cancel", default=None
)


def enable_chat_stream() -> contextvars.Token[bool]:
    return _CHAT_STREAM.set(True)


def reset_chat_stream(token: contextvars.Token[bool]) -> None:
    _CHAT_STREAM.reset(token)


def bind_stream_handle(handle: object) -> contextvars.Token[object | None]:
    return _STREAM_HANDLE.set(handle)


def reset_stream_handle(token: contextvars.Token[object | None]) -> None:
    _STREAM_HANDLE.reset(token)


def current_stream_handle() -> object | None:
    return _STREAM_HANDLE.get()


def bind_cancel_event(event: object) -> contextvars.Token[object | None]:
    return _CANCEL_EVENT.set(event)


def reset_cancel_event(token: contextvars.Token[object | None]) -> None:
    _CANCEL_EVENT.reset(token)


def chat_cancelled() -> bool:
    event = _CANCEL_EVENT.get()
    return bool(event is not None and getattr(event, "is_set", lambda: False)())


def raise_if_chat_cancelled() -> None:
    if chat_stream_enabled() and chat_cancelled():
        import data.pipelines.rag as rag

        raise rag.GenerationCancelled("Generation cancelled")


def chat_stream_enabled() -> bool:
    return bool(_CHAT_STREAM.get())


def emit_delta(text: str) -> None:
    if not text or not chat_stream_enabled():
        return
    from langgraph.config import get_stream_writer

    get_stream_writer()({"kind": "delta", "text": text})


class AnswerExtractor:
    """Yield only the JSON answer string. Hold the rest of the evaluation object."""

    def __init__(self) -> None:
        self._raw = ""
        self._mode = "detect"
        self._answer = ""
        self._escape = False
        self._unicode = ""
        self._in_answer = False
        self._key_buf = ""
        self._seen_answer_key = False
        self._await_colon = False
        self._await_quote = False
        self._plain = False

    def feed(self, chunk: str) -> Iterator[str]:
        self._raw += chunk
        if self._plain:
            yield chunk
            return
        if self._mode == "detect":
            stripped = self._raw.lstrip()
            if not stripped:
                return
            if stripped.startswith("```"):
                if "\n" not in stripped and len(stripped) < 8:
                    return
                body = stripped.split("\n", 1)
                stripped = body[1] if len(body) == 2 else ""
                if not stripped:
                    return
            if not stripped.startswith("{"):
                self._plain = True
                yield self._raw
                self._raw = ""
                return
            self._mode = "json"
        if self._mode == "json" and not self._in_answer:
            yield from self._scan_for_answer(chunk if not self._plain else "")
            return
        if self._in_answer:
            yield from self._read_answer_chars(chunk)

    def finish(self) -> Iterator[str]:
        if self._plain or self._mode == "detect":
            leftover = self._raw
            self._raw = ""
            if leftover:
                yield leftover
            return
        if self._in_answer:
            return
        # JSON never exposed an answer string. The caller parses the full body.

    def _scan_for_answer(self, chunk: str) -> Iterator[str]:
        del chunk
        text = self._raw
        marker = '"answer"'
        idx = text.find(marker)
        if idx < 0:
            return
        rest = text[idx + len(marker) :]
        colon = rest.find(":")
        if colon < 0:
            return
        after = rest[colon + 1 :].lstrip()
        if not after:
            return
        if after[0] != '"':
            return
        self._in_answer = True
        self._seen_answer_key = True
        yield from self._read_answer_chars(after[1:])

    def _read_answer_chars(self, chunk: str) -> Iterator[str]:
        out: list[str] = []
        i = 0
        while i < len(chunk):
            ch = chunk[i]
            if self._unicode:
                self._unicode += ch
                if len(self._unicode) == 5:
                    try:
                        out.append(chr(int(self._unicode[1:], 16)))
                    except ValueError:
                        out.append(self._unicode)
                    self._unicode = ""
                i += 1
                continue
            if self._escape:
                self._escape = False
                mapping = {
                    '"': '"',
                    "\\": "\\",
                    "/": "/",
                    "b": "\b",
                    "f": "\f",
                    "n": "\n",
                    "r": "\r",
                    "t": "\t",
                }
                if ch == "u":
                    self._unicode = "u"
                else:
                    out.append(mapping.get(ch, ch))
                i += 1
                continue
            if ch == "\\":
                self._escape = True
                i += 1
                continue
            if ch == '"':
                self._in_answer = False
                self._mode = "done"
                break
            out.append(ch)
            i += 1
        text = "".join(out)
        if text:
            self._answer += text
            yield text
