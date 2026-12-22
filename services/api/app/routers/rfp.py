"""RFP intake and Part 2 HTTP routes.

Routers create tickets, store PDFs, enqueue ``run_intake`` / ``run_response``,
and query Postgres. They contain no conversion, classifier, graph, generator,
or evaluator logic.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, col, select

from app.config import Settings, get_settings
from app.deps import current_user_email
from app.errors import STORAGE_UNAVAILABLE

logger = logging.getLogger("brasaland.rfp")

# FastAPI BackgroundTasks keep yield-dependencies open until the task
# finishes. Staff auth holds TinyDB ``_db_lock`` for that whole window, so a
# second concurrent upload would block on login/token lookup. Detach intake
# and Part 2 onto daemon threads so POST can return 202 and close the request.
_INTAKE_THREADS: list[threading.Thread] = []
_RESPONSE_THREADS: list[threading.Thread] = []
_APPROVAL_THREADS: list[threading.Thread] = []


def _enqueue_intake(ticket_id: UUID) -> None:
    thread = threading.Thread(
        target=run_intake,
        args=(ticket_id,),
        daemon=True,
        name=f"rfp-intake-{ticket_id}",
    )
    thread.start()
    _INTAKE_THREADS.append(thread)


def _enqueue_response(ticket_id: UUID) -> None:
    """Start Part 2 on a daemon thread (same mechanism as Part 1 intake).

    The ticket is claimed on the request thread before enqueue, so the worker
    runs with ``already_claimed=True``.
    """
    thread = threading.Thread(
        target=run_response,
        kwargs={"ticket_id": ticket_id, "already_claimed": True},
        daemon=True,
        name=f"rfp-response-{ticket_id}",
    )
    thread.start()
    _RESPONSE_THREADS.append(thread)


def join_intake_threads(timeout: float = 5.0) -> None:
    """Test helper: wait for intake threads started by this process."""
    for thread in list(_INTAKE_THREADS):
        thread.join(timeout=timeout)


def join_response_threads(timeout: float = 5.0) -> None:
    """Test helper: wait for Part 2 threads started by this process."""
    for thread in list(_RESPONSE_THREADS):
        thread.join(timeout=timeout)

_REPO = Path(__file__).resolve().parents[4]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from data.pipelines.rfp_intake.constants import (  # noqa: E402
    DEFAULT_STALL_THRESHOLD_SECONDS,
    DEPARTMENTS,
    DomainConstraintError,
    assert_department_id,
)
from data.pipelines.rfp_intake.db import get_engine  # noqa: E402
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)
from data.pipelines.rfp_intake.runner import run_intake  # noqa: E402
from data.pipelines.rfp_intake.storage import delete_pdf, store_pdf  # noqa: E402
from data.pipelines.rfp_approval.config import CEO_NAME  # noqa: E402
from data.pipelines.rfp_approval.coordinator import submit_ceo_decision  # noqa: E402
from data.pipelines.rfp_approval.decisions import (  # noqa: E402
    ensure_ticket_mutable,
    record_manual_annual_value,
)
from data.pipelines.rfp_approval.graph import (  # noqa: E402
    ApprovalGateError,
    resume_approval,
    start_approval,
)
from data.pipelines.rfp_approval.models import FinalDocument  # noqa: E402
from data.pipelines.rfp_approval.synthesize import (  # noqa: E402
    approval_overview,
    approval_progress,
)
from data.pipelines.rfp_approval.trace import ticket_trace  # noqa: E402
from data.pipelines.rfp_response.claim import ClaimRejected, claim_for_drafting  # noqa: E402
from data.pipelines.rfp_response.loop import run_response  # noqa: E402
from data.pipelines.rfp_response.synthesizer import part2_progress  # noqa: E402

router = APIRouter(
    prefix="/rfp",
    tags=["rfp"],
    dependencies=[Depends(current_user_email)],
)

_CLAIM_HTTP = {
    "not_found": status.HTTP_404_NOT_FOUND,
    "discarded": status.HTTP_409_CONFLICT,
    "failed": status.HTTP_409_CONFLICT,
    "stalled": status.HTTP_409_CONFLICT,
    "already_claimed": status.HTTP_409_CONFLICT,
    "not_intake_complete": status.HTTP_409_CONFLICT,
    "missing_routing_flag": status.HTTP_409_CONFLICT,
}

_PDF_MAGIC = b"%PDF"
_ALLOWED_CONTENT_TYPES = {
    "application/pdf",
    "application/x-pdf",
    "binary/octet-stream",
    "application/octet-stream",
}


class UploadAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    status: str = "analyzing"


class DepartmentSectionView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    department_id: str
    key_aspects: list[str]
    open_questions: list[str]
    suggested_contact_role: str | None = None
    section_refs: list[str] = Field(default_factory=list)
    prompt_context: str | None = None
    draft_content: str | None = None
    evaluation_results: dict[str, Any] | None = None
    approval_status: str | None = None
    needs_human_review: bool = False


class RfpMetadataView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_name: str | None = None
    location: str | None = None
    service_type: str | None = None
    scope: str | None = None
    deadline: str | None = None
    budget_range: str | None = None
    departments_needed: list[str] | None = None
    readability_scores: dict[str, Any] | None = None
    classifier_is_rfp: bool | None = None
    classifier_confidence: float | None = None
    classifier_reason: str | None = None
    classifier_detected_departments: list[str] | None = None
    routing_notes: dict[str, Any] | None = None


class TicketDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    rfp_id: UUID
    status: str
    raw_pdf_path: str
    markdown_path: str | None = None
    synthesizer_summary: str | None = None
    synthesizer_payload: dict[str, Any] | None = None
    pipeline_error: str | None = None
    pipeline_failed_at: datetime | None = None
    stalled: bool = False
    created_at: datetime
    updated_at: datetime
    analyzing_at: datetime | None = None
    discarded_at: datetime | None = None
    intake_complete_at: datetime | None = None
    drafting_at: datetime | None = None
    under_evaluation_at: datetime | None = None
    needs_human_review_at: datetime | None = None
    waiting_for_approval_at: datetime | None = None
    done_at: datetime | None = None
    metadata: RfpMetadataView | None = None
    departments: list[DepartmentSectionView] = Field(default_factory=list)
    assignment_tickets: list[dict[str, Any]] = Field(default_factory=list)
    part2_progress: dict[str, Any] | None = None
    average_iterations: float | None = None
    approval_progress: dict[str, Any] | None = None


class GenerateAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    status: str = "drafting"


class TicketListItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    status: str
    raw_pdf_path: str
    created_at: datetime
    updated_at: datetime
    pipeline_error: str | None = None
    pipeline_failed_at: datetime | None = None
    stalled: bool = False
    client_name: str | None = None
    rfp_id: UUID
    location: str | None = None
    service_type: str | None = None
    classifier_is_rfp: bool | None = None
    part2_progress: dict[str, Any] | None = None
    approval_progress: dict[str, Any] | None = None


class TicketListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[TicketListItem]
    limit: int


def _storage_unavailable(exc: Exception) -> HTTPException:
    logger.exception("RFP storage unavailable")
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=STORAGE_UNAVAILABLE,
    )


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def get_rfp_db() -> Iterator[Session]:
    settings = get_settings()
    if not settings.database_url:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=STORAGE_UNAVAILABLE,
        )
    try:
        db = Session(get_engine())
    except Exception as exc:  # noqa: BLE001
        raise _storage_unavailable(exc) from exc
    try:
        yield db
    finally:
        db.close()


def _validate_pdf(
    *,
    filename: str | None,
    content_type: str | None,
    payload: bytes,
    max_bytes: int,
) -> None:
    if not payload:
        raise _bad_request("Empty file")
    if len(payload) > max_bytes:
        raise _bad_request(
            f"File exceeds size limit of {max_bytes} bytes"
        )
    name = (filename or "").strip().lower()
    if not name.endswith(".pdf"):
        raise _bad_request("Only PDF uploads are accepted")
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype and ctype not in _ALLOWED_CONTENT_TYPES:
        raise _bad_request("Only PDF uploads are accepted")
    if not payload.startswith(_PDF_MAGIC):
        raise _bad_request("Unreadable or non-PDF payload")


def _stall_threshold_seconds() -> int:
    try:
        return int(get_settings().rfp_stall_threshold_seconds)
    except Exception:  # noqa: BLE001
        return DEFAULT_STALL_THRESHOLD_SECONDS


def _is_stalled(ticket: Ticket) -> bool:
    """Derived flag: analyzing with no error past the stall threshold.

    Tickets with ``pipeline_error`` stay ``analyzing`` but are failure-visible
    via that field — they are not labeled stalled. No new status values.
    """
    if ticket.status != "analyzing" or ticket.pipeline_error:
        return False
    started = ticket.analyzing_at or ticket.updated_at or ticket.created_at
    if started is None:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - started).total_seconds()
    return age >= _stall_threshold_seconds()


def _section_needs_review(section: DepartmentSection) -> bool:
    payload = section.evaluation_results or {}
    return bool(payload.get("needs_human_review"))


def _ticket_detail(
    ticket: Ticket,
    meta: RfpMetadata | None,
    sections: list[DepartmentSection],
) -> TicketDetail:
    meta_view = None
    if meta is not None:
        meta_view = RfpMetadataView(
            client_name=meta.client_name,
            location=meta.location,
            service_type=meta.service_type,
            scope=meta.scope,
            deadline=meta.deadline,
            budget_range=meta.budget_range,
            departments_needed=meta.departments_needed,
            readability_scores=meta.readability_scores,
            classifier_is_rfp=meta.classifier_is_rfp,
            classifier_confidence=meta.classifier_confidence,
            classifier_reason=meta.classifier_reason,
            classifier_detected_departments=meta.classifier_detected_departments,
            routing_notes=meta.routing_notes,
        )
    progress = part2_progress(
        ticket,
        sections,
        stall_seconds=_stall_threshold_seconds(),
    )
    assignments = [
        {
            "department": section.department_id,
            "assigned_content": section.draft_content or "",
            "evaluation": dict(section.evaluation_results or {}),
            "approval_status": section.approval_status or "pending",
        }
        for section in sections
        if section.draft_content is not None or section.evaluation_results is not None
    ]
    avg = None
    if assignments:
        values = [
            int((item.get("evaluation") or {}).get("iterations") or 0)
            for item in assignments
            if (item.get("evaluation") or {}).get("iterations") is not None
        ]
        if values:
            avg = sum(values) / len(values)
    return TicketDetail(
        ticket_id=ticket.ticket_id,
        rfp_id=ticket.rfp_id,
        status=ticket.status,
        raw_pdf_path=ticket.raw_pdf_path,
        markdown_path=ticket.markdown_path,
        synthesizer_summary=ticket.synthesizer_summary,
        synthesizer_payload=ticket.synthesizer_payload,
        pipeline_error=ticket.pipeline_error,
        pipeline_failed_at=ticket.pipeline_failed_at,
        stalled=_is_stalled(ticket),
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        analyzing_at=ticket.analyzing_at,
        discarded_at=ticket.discarded_at,
        intake_complete_at=ticket.intake_complete_at,
        drafting_at=ticket.drafting_at,
        under_evaluation_at=ticket.under_evaluation_at,
        needs_human_review_at=ticket.needs_human_review_at,
        waiting_for_approval_at=ticket.waiting_for_approval_at,
        done_at=ticket.done_at,
        metadata=meta_view,
        departments=[
            DepartmentSectionView(
                department_id=section.department_id,
                key_aspects=list(section.key_aspects or []),
                open_questions=list(section.open_questions or []),
                suggested_contact_role=section.suggested_contact_role,
                section_refs=list(section.section_refs or []),
                prompt_context=section.prompt_context,
                draft_content=section.draft_content,
                evaluation_results=section.evaluation_results,
                approval_status=section.approval_status,
                needs_human_review=_section_needs_review(section),
            )
            for section in sections
        ],
        assignment_tickets=assignments,
        part2_progress=progress,
        average_iterations=avg,
        approval_progress=_approval_progress_or_none(ticket.ticket_id),
    )


def _claim_http_error(exc: ClaimRejected) -> HTTPException:
    code = getattr(exc, "code", "not_intake_complete")
    return HTTPException(
        status_code=_CLAIM_HTTP.get(code, status.HTTP_409_CONFLICT),
        detail={"code": code, "message": str(exc)},
    )


@router.post(
    "/upload",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_rfp(
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_rfp_db)],
    file: UploadFile = File(...),
) -> UploadAccepted:
    try:
        payload = await file.read()
    except Exception as exc:  # noqa: BLE001
        raise _bad_request("Unreadable payload") from exc

    _validate_pdf(
        filename=file.filename,
        content_type=file.content_type,
        payload=payload,
        max_bytes=settings.rfp_max_upload_bytes,
    )

    ticket = Ticket.create(raw_pdf_path="pending")
    relative: str | None = None
    try:
        # Write file first, then insert. On DB failure delete the PDF so we do
        # not leave orphans under data/raw/rfp/. A committed ticket always
        # points at a file that was written before the insert.
        relative = store_pdf(ticket.ticket_id, payload)
        ticket.raw_pdf_path = relative
        db.add(ticket)
        db.commit()
        db.refresh(ticket)
    except HTTPException:
        if relative is not None:
            delete_pdf(ticket.ticket_id)
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        if relative is not None:
            delete_pdf(ticket.ticket_id)
        raise _storage_unavailable(exc) from exc

    _enqueue_intake(ticket.ticket_id)
    return UploadAccepted(ticket_id=ticket.ticket_id, status=ticket.status)


@router.post(
    "/tickets/{ticket_id}/generate",
    response_model=GenerateAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def generate_proposal(
    ticket_id: UUID,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> GenerateAccepted:
    """Claim an ``intake_complete`` ticket and start Part 2 in the background.

    Claim errors map to distinct ``detail.code`` values from
    ``claim_for_drafting``. The router does not run generators or evaluators.
    """
    try:
        ticket = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).first()
    except Exception as exc:  # noqa: BLE001
        raise _storage_unavailable(exc) from exc
    if ticket is None:
        raise _claim_http_error(ClaimRejected("not_found", f"ticket {ticket_id} does not exist"))
    try:
        claimed = claim_for_drafting(ticket_id)
    except ClaimRejected as exc:
        raise _claim_http_error(exc) from exc
    _enqueue_response(ticket_id)
    return GenerateAccepted(ticket_id=claimed.ticket_id, status=claimed.status)


@router.get("/tickets/{ticket_id}", response_model=TicketDetail)
def get_ticket(
    ticket_id: UUID,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> TicketDetail:
    try:
        ticket = db.exec(
            select(Ticket).where(Ticket.ticket_id == ticket_id)
        ).first()
    except Exception as exc:  # noqa: BLE001
        raise _storage_unavailable(exc) from exc
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )
    meta = db.exec(
        select(RfpMetadata).where(RfpMetadata.ticket_id == ticket_id)
    ).first()
    sections = list(
        db.exec(
            select(DepartmentSection).where(
                DepartmentSection.ticket_id == ticket_id
            )
        ).all()
    )
    return _ticket_detail(ticket, meta, sections)


@router.get("/tickets", response_model=TicketListResponse)
def list_tickets(
    db: Annotated[Session, Depends(get_rfp_db)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
) -> TicketListResponse:
    try:
        statement = select(Ticket).order_by(col(Ticket.created_at).desc()).limit(limit)
        if status_filter is not None:
            statement = (
                select(Ticket)
                .where(Ticket.status == status_filter)
                .order_by(col(Ticket.created_at).desc())
                .limit(limit)
            )
        rows = list(db.exec(statement).all())
    except Exception as exc:  # noqa: BLE001
        raise _storage_unavailable(exc) from exc
    meta_by_ticket: dict[UUID, RfpMetadata] = {}
    if rows:
        ticket_ids = [row.ticket_id for row in rows]
        meta_rows = list(
            db.exec(
                select(RfpMetadata).where(col(RfpMetadata.ticket_id).in_(ticket_ids))
            ).all()
        )
        meta_by_ticket = {meta.ticket_id: meta for meta in meta_rows}
    section_by_ticket: dict[UUID, list[DepartmentSection]] = {row.ticket_id: [] for row in rows}
    if rows:
        section_rows = list(
            db.exec(
                select(DepartmentSection).where(
                    col(DepartmentSection.ticket_id).in_([row.ticket_id for row in rows])
                )
            ).all()
        )
        for section in section_rows:
            section_by_ticket.setdefault(section.ticket_id, []).append(section)
    return TicketListResponse(
        limit=limit,
        items=[
            TicketListItem(
                ticket_id=row.ticket_id,
                status=row.status,
                raw_pdf_path=row.raw_pdf_path,
                created_at=row.created_at,
                updated_at=row.updated_at,
                pipeline_error=row.pipeline_error,
                pipeline_failed_at=row.pipeline_failed_at,
                stalled=_is_stalled(row),
                client_name=(
                    None
                    if (meta := meta_by_ticket.get(row.ticket_id)) is None
                    else meta.client_name
                ),
                rfp_id=row.rfp_id,
                location=None if meta is None else meta.location,
                service_type=None if meta is None else meta.service_type,
                classifier_is_rfp=None if meta is None else meta.classifier_is_rfp,
                part2_progress=part2_progress(
                    row,
                    section_by_ticket.get(row.ticket_id, []),
                    stall_seconds=_stall_threshold_seconds(),
                ),
                approval_progress=_approval_progress_or_none(row.ticket_id),
            )
            for row in rows
        ],
    )


class ApprovalAccepted(BaseModel):
    """Staff JWT proves a logged-in user. The owner or CEO name is a separate input."""

    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    accepted: bool = True


class DepartmentDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject", "request_changes"]
    actor: str = Field(min_length=1)
    comment: str | None = None


class CeoDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    actor: str = Field(min_length=1)
    annual_value_usd: Decimal
    comment: str | None = None


class ManualAnnualValueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_usd: Decimal


class DepartmentOverview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    department_id: str
    approval_status: str | None = None
    owner: str
    approver: str | None = None
    approved_at: str | None = None
    approval_time_seconds: int | None = None
    change_rounds: int
    change_limit_reached: bool
    needs_human_review: bool
    awaiting_decision: bool
    regenerating: bool = False
    regeneration_error: str | None = None
    draft: str | None = None
    evaluation: dict[str, Any] | None = None


class DecisionView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: str
    department_id: str | None = None
    decision: str
    actor: str
    comment: str | None = None
    annual_value_usd: str | None = None
    created_at: str


class ArbitrationView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trigger_id: str
    recorded: bool
    outcome: str | None = None
    resolution: str | None = None
    reason: str | None = None
    round: int | None = None
    arbiter: str | None = None
    escalated: bool = False
    escalated_to: str | None = None


class AnnualValueView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_usd: str | None = None
    source: str
    actor: str | None = None
    above_threshold: bool | None = None


class FinalDocumentAvailability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    available: bool
    content_sha256: str | None = None
    review_sha256: str | None = None
    generated_at: str | None = None


class CeoGateView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    awaiting_decision: bool
    annual_value_usd: str | None = None
    source: str | None = None
    actor: str | None = None
    departments_continue: bool | None = None


class ApprovalOverview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    status: str
    ready: bool
    reasons: list[str]
    proposal_cycle_time_seconds: int | None = None
    annual_value: AnnualValueView
    final_document: FinalDocumentAvailability
    ceo_gate: CeoGateView
    departments: list[DepartmentOverview]
    decisions: list[DecisionView]
    arbitration: list[ArbitrationView]


class ApprovalTraceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    traces: list[dict[str, Any]]


class FinalDocumentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    proposal_markdown: str
    proposal_sha256: str
    review_markdown: str | None = None
    review_sha256: str | None = None
    total_estimated_value: str | None = None
    value_source: str | None = None
    generated_at: datetime
    sections: list[dict[str, Any]]


def join_approval_threads(timeout: float = 30.0) -> None:
    """Test helper: wait for approval threads started by this process."""
    for thread in list(_APPROVAL_THREADS):
        thread.join(timeout=timeout)


def _approval_progress_or_none(ticket_id: UUID) -> dict[str, Any] | None:
    """Progress for a stored ticket. An unsaved detail object has none."""
    try:
        return approval_progress(ticket_id)
    except ApprovalGateError:
        return None
    except RuntimeError as exc:
        if "DATABASE_URL" in str(exc):
            return None
        raise


def _approval_database_url() -> str:
    url = get_settings().database_url
    if not url:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=STORAGE_UNAVAILABLE,
        )
    return url


def _approval_http(exc: Exception) -> HTTPException:
    if isinstance(exc, (ApprovalGateError, DomainConstraintError)):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    raise exc


def _require_ticket(db: Session, ticket_id: UUID) -> Ticket:
    try:
        row = db.exec(select(Ticket).where(Ticket.ticket_id == ticket_id)).one_or_none()
    except Exception as exc:  # noqa: BLE001
        raise _storage_unavailable(exc) from exc
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ticket not found")
    return row


def _enqueue_approval(name: str, target: Any, kwargs: dict[str, Any]) -> None:
    def run() -> None:
        try:
            target(**kwargs)
        except Exception:
            logger.exception("approval task %s failed", name)

    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    _APPROVAL_THREADS.append(thread)


def _accepted(ticket_id: UUID) -> ApprovalAccepted:
    return ApprovalAccepted(ticket_id=ticket_id, accepted=True)


@router.post(
    "/tickets/{ticket_id}/approval/start",
    response_model=ApprovalAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_ticket_approval(
    ticket_id: UUID,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> ApprovalAccepted:
    _require_ticket(db, ticket_id)
    try:
        ensure_ticket_mutable(ticket_id)
    except DomainConstraintError as exc:
        raise _approval_http(exc) from exc
    url = _approval_database_url()
    _enqueue_approval(
        f"rfp-approval-start-{ticket_id}",
        start_approval,
        {"ticket_id": ticket_id, "database_url": url},
    )
    return _accepted(ticket_id)


@router.get("/tickets/{ticket_id}/approval", response_model=ApprovalOverview)
def get_approval_overview(
    ticket_id: UUID,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> ApprovalOverview:
    _require_ticket(db, ticket_id)
    try:
        payload = approval_overview(ticket_id, database_url=_approval_database_url())
    except (ApprovalGateError, DomainConstraintError, ValueError) as exc:
        raise _approval_http(exc) from exc
    return ApprovalOverview.model_validate(payload)


@router.post(
    "/tickets/{ticket_id}/approval/decisions/{department_id}",
    response_model=ApprovalAccepted,
)
def submit_department_decision(
    ticket_id: UUID,
    department_id: str,
    body: DepartmentDecisionRequest,
    response: Response,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> ApprovalAccepted:
    _require_ticket(db, ticket_id)
    try:
        department = assert_department_id(department_id)
    except ValueError as exc:
        raise _approval_http(exc) from exc
    owner = DEPARTMENTS[department].owner
    if body.actor != owner:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"actor {body.actor!r} cannot decide for {department}; owner is {owner}",
        )
    if body.decision == "request_changes" and not (body.comment or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="request_changes requires a comment",
        )
    try:
        ensure_ticket_mutable(ticket_id)
    except DomainConstraintError as exc:
        raise _approval_http(exc) from exc
    url = _approval_database_url()
    kwargs = {
        "ticket_id": ticket_id,
        "department_id": department,
        "decision": body.decision,
        "actor": body.actor,
        "comment": body.comment,
        "database_url": url,
    }
    if body.decision == "request_changes":
        response.status_code = status.HTTP_202_ACCEPTED
        _enqueue_approval(f"rfp-approval-decision-{ticket_id}-{department}", resume_approval, kwargs)
        return ApprovalAccepted(ticket_id=ticket_id, accepted=True)
    try:
        resume_approval(**kwargs)
    except (ApprovalGateError, DomainConstraintError, ValueError) as exc:
        raise _approval_http(exc) from exc
    return _accepted(ticket_id)


@router.post(
    "/tickets/{ticket_id}/approval/ceo",
    response_model=ApprovalAccepted,
)
def submit_ceo(
    ticket_id: UUID,
    body: CeoDecisionRequest,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> ApprovalAccepted:
    _require_ticket(db, ticket_id)
    if body.actor != CEO_NAME:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"actor {body.actor!r} cannot decide the CEO gate; authority is {CEO_NAME}",
        )
    if body.annual_value_usd < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="annual value must be a non-negative USD amount",
        )
    try:
        submit_ceo_decision(
            ticket_id,
            body.decision,
            body.actor,
            annual_value_usd=body.annual_value_usd,
            comment=body.comment,
            database_url=_approval_database_url(),
        )
    except (ApprovalGateError, DomainConstraintError, ValueError) as exc:
        raise _approval_http(exc) from exc
    return _accepted(ticket_id)


@router.post(
    "/tickets/{ticket_id}/approval/annual-value",
    response_model=ApprovalAccepted,
)
def submit_manual_annual_value(
    ticket_id: UUID,
    body: ManualAnnualValueRequest,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> ApprovalAccepted:
    """Record Camila Ospina's figure. The route does not accept a different actor."""
    _require_ticket(db, ticket_id)
    if body.amount_usd < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="manual annual value must be a non-negative USD amount",
        )
    try:
        record_manual_annual_value(
            ticket_id,
            body.amount_usd,
            database_url=_approval_database_url(),
        )
    except (ApprovalGateError, DomainConstraintError, ValueError) as exc:
        raise _approval_http(exc) from exc
    return _accepted(ticket_id)


@router.get("/tickets/{ticket_id}/approval/trace", response_model=ApprovalTraceResponse)
def get_approval_trace(
    ticket_id: UUID,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> ApprovalTraceResponse:
    _require_ticket(db, ticket_id)
    try:
        traces = ticket_trace(ticket_id)
    except (ApprovalGateError, DomainConstraintError, ValueError) as exc:
        raise _approval_http(exc) from exc
    return ApprovalTraceResponse(ticket_id=ticket_id, traces=traces)


@router.get("/tickets/{ticket_id}/approval/document", response_model=FinalDocumentResponse)
def get_final_document(
    ticket_id: UUID,
    db: Annotated[Session, Depends(get_rfp_db)],
) -> FinalDocumentResponse:
    ticket = _require_ticket(db, ticket_id)
    try:
        row = db.exec(
            select(FinalDocument).where(FinalDocument.ticket_id == ticket_id)
        ).one_or_none()
    except Exception as exc:  # noqa: BLE001
        raise _storage_unavailable(exc) from exc
    if ticket.status != "done" or row is None or not row.document_markdown or not row.content_sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="final document is not ready",
        )
    amount = None if row.total_estimated_value is None else format(row.total_estimated_value, "f")
    return FinalDocumentResponse(
        ticket_id=ticket_id,
        proposal_markdown=row.document_markdown,
        proposal_sha256=row.content_sha256,
        review_markdown=row.review_markdown,
        review_sha256=row.review_sha256,
        total_estimated_value=amount,
        value_source=row.value_source,
        generated_at=row.generated_at,
        sections=list(row.sections or []),
    )
