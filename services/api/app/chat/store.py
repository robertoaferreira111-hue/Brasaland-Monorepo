"""Process-memory ChatSession and message store.

Sessions die with the process. session_id values are uuid-based and are not
reissued after a restart because a new process starts with an empty store
and a new uuid.
"""

from __future__ import annotations

import threading
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

AGENT_ID = "manager_support"
SESSION_STATUSES = frozenset({"active", "interrupted", "closed"})
MESSAGE_ROLES = frozenset({"user", "assistant"})
MESSAGE_STATUSES = frozenset({"completed", "streaming", "interrupted"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_session_id() -> str:
    return f"chat_{uuid.uuid4().hex}"


def new_message_id() -> str:
    return f"msg_{uuid.uuid4().hex}"


@dataclass
class ChatMessage:
    message_id: str
    role: str
    content: str
    status: str

    def as_dict(self) -> dict[str, str]:
        return {
            "message_id": self.message_id,
            "role": self.role,
            "content": self.content,
            "status": self.status,
        }


@dataclass
class ChatSession:
    session_id: str
    agent_id: str
    user_id: str
    location_id: str
    status: str
    created_at: str
    messages: list[ChatMessage] = field(default_factory=list)
    last_seq: int = 0

    def as_public(self) -> dict[str, str]:
        return {
            "session_id": self.session_id,
            "agent_id": self.agent_id,
            "user_id": self.user_id,
            "location_id": self.location_id,
            "status": self.status,
            "created_at": self.created_at,
        }


class ChatStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, ChatSession] = {}

    def reset_for_tests(self) -> None:
        with self._lock:
            self._sessions.clear()

    def create(self, *, user_id: str, location_id: str) -> ChatSession:
        session = ChatSession(
            session_id=new_session_id(),
            agent_id=AGENT_ID,
            user_id=user_id,
            location_id=location_id,
            status="active",
            created_at=_utc_now(),
        )
        with self._lock:
            if session.session_id in self._sessions:
                raise RuntimeError("session_id collision")
            self._sessions[session.session_id] = session
            return deepcopy(session)

    def get(self, session_id: str) -> ChatSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            return None if session is None else deepcopy(session)

    def snapshot(self, session_id: str) -> tuple[dict[str, Any], int] | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return None
            payload = {
                "session_id": session.session_id,
                "messages": [message.as_dict() for message in session.messages],
            }
            return payload, session.last_seq

    def append_user_message(self, session_id: str, text: str) -> tuple[ChatMessage, int]:
        with self._lock:
            session = self._require(session_id)
            message = ChatMessage(
                message_id=new_message_id(),
                role="user",
                content=text,
                status="completed",
            )
            session.messages.append(message)
            session.last_seq += 1
            return deepcopy(message), session.last_seq

    def start_assistant_message(self, session_id: str) -> tuple[ChatMessage, int]:
        with self._lock:
            session = self._require(session_id)
            if session.status == "interrupted":
                session.status = "active"
            message = ChatMessage(
                message_id=new_message_id(),
                role="assistant",
                content="",
                status="streaming",
            )
            session.messages.append(message)
            session.last_seq += 1
            return deepcopy(message), session.last_seq

    def append_assistant_token(
        self, session_id: str, message_id: str, token: str
    ) -> tuple[ChatMessage, int]:
        with self._lock:
            session = self._require(session_id)
            message = self._require_message(session, message_id)
            if message.role != "assistant" or message.status != "streaming":
                raise ValueError("assistant message is not streaming")
            message.content += token
            session.last_seq += 1
            return deepcopy(message), session.last_seq

    def set_assistant_content(
        self, session_id: str, message_id: str, content: str
    ) -> tuple[ChatMessage, int]:
        with self._lock:
            session = self._require(session_id)
            message = self._require_message(session, message_id)
            if message.role != "assistant":
                raise ValueError("message is not an assistant reply")
            message.content = content
            session.last_seq += 1
            return deepcopy(message), session.last_seq

    def generation_active(self, session_id: str) -> bool:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                return False
            return any(
                message.role == "assistant" and message.status == "streaming"
                for message in session.messages
            )

    def interrupt_streaming_message(
        self, session_id: str, message_id: str
    ) -> tuple[ChatMessage, int] | None:
        """Mark a still-streaming reply interrupted. Leave its released text unchanged."""
        with self._lock:
            session = self._require(session_id)
            message = self._require_message(session, message_id)
            if message.role != "assistant" or message.status != "streaming":
                return None
            message.status = "interrupted"
            session.status = "interrupted"
            session.last_seq += 1
            return deepcopy(message), session.last_seq

    def finish_assistant_message(
        self, session_id: str, message_id: str, *, interrupted: bool
    ) -> tuple[ChatMessage, int]:
        with self._lock:
            session = self._require(session_id)
            message = self._require_message(session, message_id)
            if message.role != "assistant":
                raise ValueError("message is not an assistant reply")
            if message.status != "streaming":
                return deepcopy(message), session.last_seq
            message.status = "interrupted" if interrupted else "completed"
            if interrupted:
                session.status = "interrupted"
            elif session.status == "interrupted":
                session.status = "active"
            session.last_seq += 1
            return deepcopy(message), session.last_seq

    def _require(self, session_id: str) -> ChatSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise KeyError(session_id)
        return session

    @staticmethod
    def _require_message(session: ChatSession, message_id: str) -> ChatMessage:
        for message in session.messages:
            if message.message_id == message_id:
                return message
        raise KeyError(message_id)


store = ChatStore()
