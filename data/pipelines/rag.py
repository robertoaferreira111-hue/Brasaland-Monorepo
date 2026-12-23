"""Answer a location-manager question from the Brasaland manuals.

retrieve() embeds the question with data.process.rag.embed and returns
payload dicts. generate_answer() calls the generation model. query() is
retrieve() followed by generate_answer(). This module does not expose an
HTTP route.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterator

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from data.process.rag import COLLECTION, COMPANY, embed  # noqa: E402

# Cosine scores from pplx-embed-v1-0.6b on these manuals peak near 0.61.
# Correct sections scored 0.533 to 0.610. The next unrelated sections scored
# at most 0.331, and an off-topic question peaked at 0.196. 0.45 sits in
# that gap. The reference example of 0.75 filtered out every correct chunk.
DEFAULT_MIN_SCORE = 0.45

_NOT_ENOUGH = "There is not enough information in the Brasaland manuals to answer that."

_SYSTEM = f"""You are a trained salesperson at {COMPANY}. You are answering a location manager from Operations or Marketing. Be confident and correct. Answer in English.

Use only the retrieved context. Do not invent policies, prices, dishes, or procedures. If the context does not contain the answer, say: {_NOT_ENOUGH}

Do not include a percentage, an amount, or a weight in kilograms unless that exact number appears in the context. Keep US dollar and Colombian peso amounts exactly as written in the context. Do not convert currency.

For allergens, follow the manual wording in the context literally. Never say or imply "zero risk". The manual states that "Zero cross-contamination risk" is never guaranteed.

In the answer, name the source document and section you relied on."""


class AnswerError(RuntimeError):
    """The question cannot be answered from the generation model."""


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError as exc:
        raise AnswerError(
            "python-dotenv is not installed. Run this with: "
            "uv run --project services/api python data/pipelines/rag.py"
        ) from exc
    for path in (_REPO / ".env" / "local", _REPO / ".env", _REPO / "services" / "api" / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise AnswerError(f"{name} is not set. Add it to .env before generating an answer.")
    return value


def _qdrant_base() -> str:
    _load_env()
    return os.getenv("QDRANT_URL", "http://127.0.0.1:6333").strip().rstrip("/")


def _search(vector: list[float], k: int) -> list[dict[str, Any]]:
    """Return Qdrant hits as plain dicts with score and payload."""
    request = urllib.request.Request(
        f"{_qdrant_base()}/collections/{COLLECTION}/points/search",
        data=json.dumps({"vector": vector, "limit": k, "with_payload": True}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:400]
        raise AnswerError(f"Qdrant search failed ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise AnswerError(f"Qdrant is not reachable: {exc.reason}") from exc
    hits = []
    for item in body.get("result", []):
        payload = item.get("payload")
        if not isinstance(payload, dict):
            raise AnswerError("Qdrant hit is missing a payload object")
        hits.append({"score": float(item["score"]), "payload": payload})
    return hits


def retrieve(query: str, *, k: int = 5, min_score: float = DEFAULT_MIN_SCORE) -> list[dict]:
    """Return payload dicts whose similarity score clears min_score."""
    if k < 1:
        raise AnswerError("k must be at least 1")
    vector = embed(query)
    hits = _search(vector, k)
    return [hit["payload"] for hit in hits if hit["score"] >= min_score]


def _format_context(context: list[dict]) -> str:
    blocks: list[str] = []
    for item in context:
        try:
            document = item["source_document"]
            section = item["section"]
            text = item["text"]
        except KeyError as exc:
            raise AnswerError(f"Retrieved context is missing {exc.args[0]}") from exc
        blocks.append(f"[{document} / {section}]\n{text}")
    return "\n\n".join(blocks)


def _user_prompt(question: str, context: list[dict]) -> str:
    if not context:
        return (
            "No relevant context was retrieved.\n\n"
            f"Question: {question}\n\n"
            f"Reply with exactly this sentence and nothing else: {_NOT_ENOUGH}"
        )
    return (
        "Context:\n"
        "---\n"
        f"{_format_context(context)}\n"
        "---\n\n"
        f"Question: {question}"
    )


def resolve_system_prompt(system: str | None) -> str:
    """Return the salesperson prompt unless the caller passes its own.

    POST /knowledge/query leaves system unset. The support agent passes the
    manager_support prompt. Retrieved text never belongs in this string.
    """
    if system is None:
        return _SYSTEM
    return system


def _complete(user_prompt: str, *, system: str | None = None) -> str:
    _load_env()
    generation = _required("GENERATION_MODEL")
    embedding = _required("EMBEDDING_MODEL")
    if generation == embedding:
        raise AnswerError("GENERATION_MODEL and EMBEDDING_MODEL must be different models")
    base = os.getenv("GENERATION_BASE_URL", "").strip() or _required("EMBEDDING_BASE_URL")
    key = os.getenv("GENERATION_API_KEY", "").strip() or _required("EMBEDDING_API_KEY")
    request = urllib.request.Request(
        f"{base.rstrip('/')}/chat/completions",
        data=json.dumps(
            {
                "model": generation,
                "temperature": 0,
                "messages": [
                    {"role": "system", "content": resolve_system_prompt(system)},
                    {"role": "user", "content": user_prompt},
                ],
            }
        ).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:400]
        raise AnswerError(f"Generation request failed ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise AnswerError(f"Generation endpoint is not reachable: {exc.reason}") from exc
    try:
        answer = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AnswerError("Generation response did not include choices[0].message.content") from exc
    if not isinstance(answer, str) or not answer.strip():
        raise AnswerError("Generation model returned an empty answer")
    return answer.strip()


class GenerationCancelled(AnswerError):
    """The chat stream closed the provider connection before the reply finished."""


class StreamHandle:
    """One cancellable provider read. cancel() closes the HTTP response."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._response: Any = None
        self._cancelled = threading.Event()

    def attach(self, response: Any) -> None:
        with self._lock:
            self._response = response
            cancelled = self._cancelled.is_set()
        if cancelled:
            self._close_response(response)

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            response = self._response
        if response is not None:
            self._close_response(response)

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @staticmethod
    def _close_response(response: Any) -> None:
        fp = getattr(response, "fp", None)
        raw = getattr(fp, "raw", None) if fp is not None else None
        sock = getattr(response, "_sock", None)
        if sock is None and raw is not None:
            sock = getattr(raw, "_sock", None)
        if sock is not None:
            try:
                sock.shutdown(2)
            except Exception:
                pass
        try:
            response.close()
        except Exception:
            pass
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


_CURRENT_STREAM = threading.local()


def current_stream() -> StreamHandle | None:
    return getattr(_CURRENT_STREAM, "handle", None)


def cancel_current_stream() -> None:
    handle = current_stream()
    if handle is not None:
        handle.cancel()


def _generation_settings() -> tuple[str, str, str]:
    _load_env()
    generation = _required("GENERATION_MODEL")
    embedding = _required("EMBEDDING_MODEL")
    if generation == embedding:
        raise AnswerError("GENERATION_MODEL and EMBEDDING_MODEL must be different models")
    base = os.getenv("GENERATION_BASE_URL", "").strip() or _required("EMBEDDING_BASE_URL")
    key = os.getenv("GENERATION_API_KEY", "").strip() or _required("EMBEDDING_API_KEY")
    return generation, base.rstrip("/"), key


def open_complete_stream(
    user_prompt: str,
    *,
    system: str | None = None,
    handle: StreamHandle | None = None,
) -> Iterator[str]:
    """Yield provider deltas. Chat uses this. _complete stays non-streaming."""
    generation, base, key = _generation_settings()
    handle = handle or StreamHandle()
    _CURRENT_STREAM.handle = handle
    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(
            {
                "model": generation,
                "temperature": 0,
                "stream": True,
                "messages": [
                    {"role": "system", "content": resolve_system_prompt(system)},
                    {"role": "user", "content": user_prompt},
                ],
            }
        ).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    collected: list[str] = []
    aborted = False
    try:
        if handle.cancelled:
            raise GenerationCancelled("Generation cancelled")
        try:
            response = urllib.request.urlopen(request, timeout=60)
        except urllib.error.HTTPError as exc:
            raise AnswerError(f"Generation request failed ({exc.code})") from exc
        except urllib.error.URLError as exc:
            if handle.cancelled:
                raise GenerationCancelled("Generation cancelled") from exc
            raise AnswerError("Generation endpoint is not reachable") from exc
        handle.attach(response)
        try:
            while True:
                if handle.cancelled:
                    raise GenerationCancelled("Generation cancelled")
                try:
                    raw_line = response.readline()
                except Exception as exc:
                    if handle.cancelled:
                        raise GenerationCancelled("Generation cancelled") from exc
                    raise AnswerError("Generation stream failed") from exc
                if not raw_line:
                    if handle.cancelled:
                        raise GenerationCancelled("Generation cancelled")
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    payload = json.loads(data)
                    delta = payload["choices"][0].get("delta", {}).get("content")
                except (KeyError, IndexError, TypeError, json.JSONDecodeError):
                    continue
                if isinstance(delta, str) and delta:
                    collected.append(delta)
                    yield delta
        except GenerationCancelled:
            aborted = True
            raise
        finally:
            # Capture a user abort before the cleanup close marks the handle.
            aborted = aborted or handle.cancelled
            handle.cancel()
    finally:
        _CURRENT_STREAM.handle = None
    if aborted:
        raise GenerationCancelled("Generation cancelled")
    if not "".join(collected).strip():
        raise AnswerError("Generation model returned an empty answer")


def stream_answer(
    question: str,
    context: list[dict],
    *,
    system: str | None = None,
    evaluation: bool = False,
    handle: StreamHandle | None = None,
) -> Iterator[str]:
    """Chat-only streaming twin of generate_answer. Same prompt, no second call."""
    prompt = _user_prompt(question, context)
    if evaluation:
        prompt = f"{prompt}\n\n{_EVALUATION_CONTRACT}"
    return open_complete_stream(prompt, system=system, handle=handle)


def stream_turn(
    user_message: str, *, system: str, handle: StreamHandle | None = None
) -> Iterator[str]:
    """Chat-only streaming twin of complete_turn. Same prompt."""
    if not user_message.strip():
        raise AnswerError("User message is empty")
    return open_complete_stream(user_message, system=system, handle=handle)


_EVALUATION_CONTRACT = (
    "Reply with one JSON object and no other text. "
    'Keys are "answer", "memory_action", and "proposal". '
    '"memory_action" is none, propose, approve, reject, edit, ambiguous, or discard. '
    "Use approve only for an explicit remember request about the pending proposal. "
    "Bare yes or sí alone is ambiguous, not approve. "
    "When it is propose or edit, proposal has location, category, subject, fact_text, "
    "rationale, and verification_ref. verification_ref may be null. "
    "Do not invent proposal_id, memory_id, or verification_status. "
    "Propose only a lasting operational fact the manager stated for one restaurant. "
    "Do not propose thanks, translations, one-off questions, guesses, payroll, "
    "or customer personal data."
)


def generate_answer(
    question: str,
    context: list[dict],
    *,
    system: str | None = None,
    evaluation: bool = False,
) -> str:
    """Turn retrieved payloads into one answer. Does not retrieve.

    system defaults to the knowledge-base salesperson prompt. The support
    agent passes its manager_support prompt instead. evaluation asks that
    same model call for a JSON answer and memory action. It does not call
    the model again.
    """
    prompt = _user_prompt(question, context)
    if evaluation:
        prompt = f"{prompt}\n\n{_EVALUATION_CONTRACT}"
    return _complete(prompt, system=system)


def complete_turn(user_message: str, *, system: str) -> str:
    """Send one user message under an explicit system prompt. Does not retrieve."""
    if not user_message.strip():
        raise AnswerError("User message is empty")
    return _complete(user_message, system=system)


def query(question: str) -> str:
    """Retrieve, then generate. Returns the answer string only."""
    return generate_answer(question, retrieve(question))


def main() -> None:
    questions = (
        "how many points do I need for Gold tier?",
        "does the BBQ Ribs dish have allergens?",
        "What is the wifi password for the Medellín office?",
    )
    for question in questions:
        vector = embed(question)
        hits = _search(vector, 5)
        scores = [hit["score"] for hit in hits]
        print(question)
        print(f"scores={scores}")
        print(query(question))
        print("---")


if __name__ == "__main__":
    main()
