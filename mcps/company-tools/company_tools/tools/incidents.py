"""Incident tool. Calls the live incidents API for reads and the approved writes."""

from __future__ import annotations

import re
import time
from datetime import date as date_type
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from fastmcp import FastMCP
from mcpauth import MCPAuth
from pydantic import Field

from company_tools.auth import scope_rejection
from company_tools.config import Settings
from company_tools.errors import (
    ILLEGAL_TRANSITION,
    UPSTREAM_ERROR,
    VALIDATION_ERROR,
    tool_error,
)
from company_tools.logging import log_invocation

TOOL_NAME = "manage_incident_ticket"
_ACTIONS = {"list", "get_status", "create", "update"}
_WRITE_ACTIONS = {"create", "update"}
_STATUSES = ("OPEN", "CLOSED", "DISCARDED")
_CATEGORIES = ("CUSTOMER_COMPLAINT", "EQUIPMENT", "SUPPLY", "FOOD_QUALITY", "STAFF")
_TICKET_ID = re.compile(r"^BRS-\d{6}$")
_TRANSITION = re.compile(
    r"^Illegal transition from (OPEN|CLOSED|DISCARDED) to (OPEN|CLOSED|DISCARDED)\.$"
)
_SAFE_DETAILS = {
    "Incident not found",
    "Storage unavailable",
    "Stored incident data is invalid",
}
_CREATE_FIELDS = ("date", "location_id", "category", "description", "reporter_id")


def register(mcp: FastMCP, settings: Settings, mcp_auth: MCPAuth) -> None:
    @mcp.tool(
        name=TOOL_NAME,
        description=(
            "Create, update, or read an incident in the company incidents API. "
            "get_status calls GET /api/incidents/{ticket_id}. "
            "list calls GET /api/incidents and may filter by status and category. "
            "create calls POST /api/incidents with date, location_id, category, "
            "description, reporter_id, and optional customer_id. The server assigns "
            "BRS-###### and status OPEN. "
            "update calls PATCH /api/incidents/{ticket_id}/status with the target status. "
            "Legal transitions are OPEN to CLOSED and OPEN to DISCARDED. "
            "Reads require the incidents read scope. Create and update require the incidents write scope."
        ),
    )
    def manage_incident_ticket(
        action: Annotated[
            str,
            Field(description="list, get_status, create, or update."),
        ],
        ticket_id: Annotated[
            str | None,
            Field(
                description=(
                    "Incident id shaped BRS-######. Required for get_status and update. "
                    "The server assigns it on create."
                )
            ),
        ] = None,
        status: Annotated[
            str | None,
            Field(
                description=(
                    "OPEN, CLOSED, or DISCARDED. List filter, or the target status for update. "
                    "Not accepted on create."
                )
            ),
        ] = None,
        category: Annotated[
            str | None,
            Field(
                description=(
                    "CUSTOMER_COMPLAINT, EQUIPMENT, SUPPLY, FOOD_QUALITY, or STAFF. "
                    "List filter, or the category sent on create."
                )
            ),
        ] = None,
        date: Annotated[
            str | None,
            Field(description="Incident date as YYYY-MM-DD. Required for create."),
        ] = None,
        location_id: Annotated[
            str | None,
            Field(description="Location id. Required for create."),
        ] = None,
        description: Annotated[
            str | None,
            Field(description="What happened. Required for create."),
        ] = None,
        reporter_id: Annotated[
            str | None,
            Field(description="Staff reporter id. Required for create."),
        ] = None,
        customer_id: Annotated[
            str | None,
            Field(description="Optional customer id. Sent only on create."),
        ] = None,
    ) -> dict[str, Any]:
        info = mcp_auth.auth_info
        scopes = tuple(info.scopes) if info is not None else ()
        client_id = info.client_id if info is not None and info.client_id else "unknown"
        return execute_incident_tool(
            settings,
            action=action,
            ticket_id=ticket_id,
            status=status,
            category=category,
            date=date,
            location_id=location_id,
            description=description,
            reporter_id=reporter_id,
            customer_id=customer_id,
            client_id=client_id,
            scopes=scopes,
        )


def execute_incident_tool(
    settings: Settings,
    *,
    action: str,
    ticket_id: str | None = None,
    status: str | None = None,
    category: str | None = None,
    date: str | None = None,
    location_id: str | None = None,
    description: str | None = None,
    reporter_id: str | None = None,
    customer_id: str | None = None,
    client_id: str = "unknown",
    scopes: tuple[str, ...] = (),
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    required = (
        settings.incidents_write_scope
        if action in _WRITE_ACTIONS
        else settings.incidents_scope
    )
    denied = scope_rejection(scopes, required, TOOL_NAME)
    if denied is not None:
        outcome = denied
    else:
        try:
            outcome = _dispatch(
                settings,
                action=action,
                ticket_id=ticket_id,
                status=status,
                category=category,
                date=date,
                location_id=location_id,
                description=description,
                reporter_id=reporter_id,
                customer_id=customer_id,
                transport=transport,
            )
        except httpx.TimeoutException:
            outcome = tool_error(
                UPSTREAM_ERROR,
                "The incidents API did not respond before the timeout.",
                TOOL_NAME,
            )
        except httpx.HTTPError:
            outcome = tool_error(
                UPSTREAM_ERROR,
                "The incidents API request failed.",
                TOOL_NAME,
            )
    log_invocation(
        client_id=client_id,
        tool=TOOL_NAME,
        input_summary={
            "action": action,
            "ticket_id": ticket_id,
            "status": status,
            "category": category,
            "date": date,
            "location_id": location_id,
            "description": description,
            "reporter_id": reporter_id,
            "customer_id": customer_id,
        },
        result="failure" if "error_code" in outcome else "success",
        error_code=outcome.get("error_code"),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return outcome


def _dispatch(
    settings: Settings,
    *,
    action: str,
    ticket_id: str | None,
    status: str | None,
    category: str | None,
    date: str | None,
    location_id: str | None,
    description: str | None,
    reporter_id: str | None,
    customer_id: str | None,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    if action not in _ACTIONS:
        return tool_error(
            VALIDATION_ERROR,
            "action must be list, get_status, create, or update.",
            TOOL_NAME,
        )
    invalid = _invalid_input(action, ticket_id, status, category, customer_id)
    if invalid is not None:
        return invalid
    if action == "create":
        return _create(
            settings,
            ticket_id=ticket_id,
            status=status,
            category=category,
            date=date,
            location_id=location_id,
            description=description,
            reporter_id=reporter_id,
            customer_id=customer_id,
            transport=transport,
        )
    if action == "update":
        assert ticket_id is not None and status is not None
        return _send(
            settings,
            "PATCH",
            f"/api/incidents/{quote(ticket_id, safe='')}/status",
            {"status": status},
            transport,
            many=False,
        )
    if action == "list":
        params = {
            key: value
            for key, value in (("status", status), ("category", category))
            if value
        }
        return _send(
            settings,
            "GET",
            "/api/incidents",
            None,
            transport,
            many=True,
            params=params or None,
        )
    assert ticket_id is not None
    return _send(
        settings,
        "GET",
        f"/api/incidents/{quote(ticket_id, safe='')}",
        None,
        transport,
        many=False,
    )


def _create(
    settings: Settings,
    *,
    ticket_id: str | None,
    status: str | None,
    category: str | None,
    date: str | None,
    location_id: str | None,
    description: str | None,
    reporter_id: str | None,
    customer_id: str | None,
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    if ticket_id is not None:
        return tool_error(
            VALIDATION_ERROR,
            "ticket_id is assigned by the server.",
            TOOL_NAME,
        )
    if status is not None:
        return tool_error(
            VALIDATION_ERROR,
            "status is assigned by the server. New incidents start as OPEN.",
            TOOL_NAME,
        )
    values = {
        "date": date,
        "location_id": location_id,
        "category": category,
        "description": description,
        "reporter_id": reporter_id,
    }
    missing = [name for name in _CREATE_FIELDS if not _text(values[name])]
    if missing:
        return tool_error(
            VALIDATION_ERROR,
            "create requires date, location_id, category, description, and reporter_id.",
            TOOL_NAME,
        )
    try:
        parsed = date_type.fromisoformat(_text(date) or "")
    except ValueError:
        return tool_error(VALIDATION_ERROR, "date must be YYYY-MM-DD.", TOOL_NAME)
    body = {
        "date": parsed.isoformat(),
        "location_id": _text(location_id),
        "category": category,
        "description": _text(description),
        "reporter_id": _text(reporter_id),
    }
    if customer_id is not None:
        body["customer_id"] = _text(customer_id)
    return _send(settings, "POST", "/api/incidents", body, transport, many=False)


def _invalid_input(
    action: str,
    ticket_id: str | None,
    status: str | None,
    category: str | None,
    customer_id: str | None,
) -> dict[str, str] | None:
    if ticket_id is not None and _TICKET_ID.fullmatch(ticket_id) is None:
        return tool_error(VALIDATION_ERROR, "ticket_id must match BRS-######.", TOOL_NAME)
    if status is not None and status not in _STATUSES:
        return tool_error(
            VALIDATION_ERROR,
            "status must be OPEN, CLOSED, or DISCARDED.",
            TOOL_NAME,
        )
    if category is not None and category not in _CATEGORIES:
        return tool_error(
            VALIDATION_ERROR,
            "category must be CUSTOMER_COMPLAINT, EQUIPMENT, SUPPLY, FOOD_QUALITY, or STAFF.",
            TOOL_NAME,
        )
    if customer_id is not None and not customer_id.strip():
        return tool_error(VALIDATION_ERROR, "customer_id must not be blank.", TOOL_NAME)
    if action in {"get_status", "update"} and not ticket_id:
        return tool_error(VALIDATION_ERROR, "ticket_id is required.", TOOL_NAME)
    if action == "update" and status is None:
        return tool_error(VALIDATION_ERROR, "status is required.", TOOL_NAME)
    return None


def _send(
    settings: Settings,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    transport: httpx.BaseTransport | None,
    *,
    many: bool,
    params: dict[str, str] | None = None,
) -> dict[str, Any]:
    url = f"{settings.incidents_api_base_url}{path}"
    headers = {"Authorization": f"Bearer {settings.incidents_api_token}"}
    timeout = httpx.Timeout(settings.incidents_timeout_seconds)
    with httpx.Client(timeout=timeout, transport=transport) as client:
        response = client.request(method, url, params=params, json=body, headers=headers)
    if response.status_code >= 400:
        return _http_error(response)
    try:
        payload = response.json()
    except ValueError:
        return tool_error(
            UPSTREAM_ERROR,
            "The incidents API returned a non-JSON body.",
            TOOL_NAME,
        )
    if many:
        if not isinstance(payload, list):
            return tool_error(
                UPSTREAM_ERROR,
                "The incidents API returned an unexpected body.",
                TOOL_NAME,
            )
        return {"tool": TOOL_NAME, "incidents": payload}
    if not isinstance(payload, dict):
        return tool_error(
            UPSTREAM_ERROR,
            "The incidents API returned an unexpected body.",
            TOOL_NAME,
        )
    return {"tool": TOOL_NAME, "incident": payload}


def _http_error(response: httpx.Response) -> dict[str, str]:
    detail = _safe_detail(response)
    if response.status_code == 404:
        return tool_error(UPSTREAM_ERROR, detail or "Incident not found", TOOL_NAME)
    if response.status_code == 409:
        return tool_error(
            ILLEGAL_TRANSITION,
            detail or "The incidents API rejected the status transition.",
            TOOL_NAME,
        )
    if response.status_code == 422:
        return tool_error(
            VALIDATION_ERROR,
            "The incidents API rejected the request.",
            TOOL_NAME,
        )
    if response.status_code in {401, 403}:
        return tool_error(
            UPSTREAM_ERROR,
            "The incidents API rejected the service credential.",
            TOOL_NAME,
        )
    if response.status_code >= 500:
        return tool_error(
            UPSTREAM_ERROR,
            detail or "The incidents API is unavailable.",
            TOOL_NAME,
        )
    return tool_error(
        UPSTREAM_ERROR,
        f"The incidents API returned {response.status_code}.",
        TOOL_NAME,
    )


def _safe_detail(response: httpx.Response) -> str | None:
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    detail = body.get("detail")
    if isinstance(detail, str) and (detail in _SAFE_DETAILS or _TRANSITION.fullmatch(detail)):
        return detail
    return None


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    text = value.strip()
    return text or None
