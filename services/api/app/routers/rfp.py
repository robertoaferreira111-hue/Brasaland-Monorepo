"""RFP intake HTTP routes: async PDF upload, ticket GET, and list.

Routers create tickets, store PDFs, and enqueue ``run_intake``. They contain
no conversion, classifier, or graph logic.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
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
# onto a daemon thread so POST can return 202 and close the request context.
_INTAKE_THREADS: list[threading.Thread] = []


def _enqueue_intake(ticket_id: UUID) -> None:
    thread = threading.Thread(
        target=run_intake,
        args=(ticket_id,),
        daemon=True,
        name=f"rfp-intake-{ticket_id}",
    )
    thread.start()
    _INTAKE_THREADS.append(thread)


def join_intake_threads(timeout: float = 5.0) -> None:
    """Test helper: wait for intake threads started by this process."""
    for thread in list(_INTAKE_THREADS):
        thread.join(timeout=timeout)

_REPO = Path(__file__).resolve().parents[4]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from data.pipelines.rfp_intake.constants import (  # noqa: E402
    DEFAULT_STALL_THRESHOLD_SECONDS,
)
from data.pipelines.rfp_intake.db import get_engine  # noqa: E402
from data.pipelines.rfp_intake.models import (  # noqa: E402
    DepartmentSection,
    RfpMetadata,
    Ticket,
)
from data.pipelines.rfp_intake.runner import run_intake  # noqa: E402
from data.pipelines.rfp_intake.storage import delete_pdf, store_pdf  # noqa: E402

router = APIRouter(
    prefix="/rfp",
    tags=["rfp"],
    dependencies=[Depends(current_user_email)],
)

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
    metadata: RfpMetadataView | None = None
    departments: list[DepartmentSectionView] = Field(default_factory=list)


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
        metadata=meta_view,
        departments=[
            DepartmentSectionView(
                department_id=section.department_id,
                key_aspects=list(section.key_aspects or []),
                open_questions=list(section.open_questions or []),
                suggested_contact_role=section.suggested_contact_role,
                section_refs=list(section.section_refs or []),
                prompt_context=section.prompt_context,
            )
            for section in sections
        ],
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
    client_by_ticket: dict[UUID, str | None] = {}
    if rows:
        ticket_ids = [row.ticket_id for row in rows]
        meta_rows = list(
            db.exec(
                select(RfpMetadata).where(col(RfpMetadata.ticket_id).in_(ticket_ids))
            ).all()
        )
        client_by_ticket = {
            meta.ticket_id: meta.client_name for meta in meta_rows
        }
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
                client_name=client_by_ticket.get(row.ticket_id),
            )
            for row in rows
        ],
    )
