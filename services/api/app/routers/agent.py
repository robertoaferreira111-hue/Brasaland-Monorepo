"""POST /agent/query. Validate input, invoke the compiled graph, map errors.

This route does not retrieve, embed, or generate. Those steps stay in the graph.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, field_validator

logger = logging.getLogger("brasaland.agent")


def _repo_root() -> Path:
    configured = os.environ.get("BRASALAND_ROOT")
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[4]


_REPO = _repo_root()
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from services.agent.graph import agent_graph  # noqa: E402
from services.agent.harness.session import counts  # noqa: E402
from services.agent.tracing import invoke_config, new_trace_id  # noqa: E402

router = APIRouter(tags=["agent"])

_EMPTY_QUESTION = "Question is empty."
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class AgentQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    session_id: str | None = None

    @field_validator("question")
    @classmethod
    def question_must_have_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("question must not be empty")
        return text

    @field_validator("session_id")
    @classmethod
    def session_id_token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if not _SESSION_ID.fullmatch(text):
            raise ValueError("session_id is invalid")
        return text


class MemoryProposalResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    operation: str
    location: str
    category: str
    subject: str
    proposed_content: str
    verification_status: str
    language: str
    rationale: str
    target_memory_id: str | None = None


class AgentQueryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str
    trace_id: str
    memory_proposal: MemoryProposalResponse | None = None


class GuardrailSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    security: int
    content: int
    structural: int
    redirects: int


def _failure_detail(error: str, trace_id: str) -> tuple[int, str]:
    if error == _EMPTY_QUESTION:
        return status.HTTP_400_BAD_REQUEST, _EMPTY_QUESTION
    if error.startswith("Generation failed"):
        return (
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Agent failed during generation. Check trace {trace_id}.",
        )
    if error.startswith("Retrieval failed"):
        return (
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Agent failed during retrieval. Check trace {trace_id}.",
        )
    return (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        f"Agent failed. Check trace {trace_id}.",
    )


@router.post(
    "/agent/query",
    response_model=AgentQueryResponse,
    response_model_exclude_none=True,
)
def agent_query(body: AgentQueryRequest) -> AgentQueryResponse:
    trace_id = new_trace_id()
    payload: dict[str, str] = {"question": body.question}
    if body.session_id:
        payload["session_id"] = body.session_id
    try:
        result = agent_graph.invoke(
            payload,
            invoke_config(trace_id),
        )
    except Exception:
        logger.exception("Agent query failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Agent failed. Check trace {trace_id}.",
        ) from None
    error = result.get("error")
    if error:
        code, detail = _failure_detail(str(error), trace_id)
        raise HTTPException(status_code=code, detail=detail) from None
    answer = result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Agent failed. Check trace {trace_id}.",
        ) from None
    proposal = result.get("memory_proposal")
    return AgentQueryResponse(
        answer=answer,
        trace_id=trace_id,
        memory_proposal=None if not isinstance(proposal, dict) else MemoryProposalResponse(**proposal),
    )


@router.get("/agent/sessions/{session_id}/guardrails", response_model=GuardrailSummary)
def guardrail_summary(session_id: str) -> GuardrailSummary:
    """Return block and redirect counts. An unknown session is all zeros."""
    if not _SESSION_ID.fullmatch(session_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="session_id is invalid",
        ) from None
    return GuardrailSummary(**counts(session_id))
