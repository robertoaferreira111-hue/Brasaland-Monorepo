"""Catalog tool. Reads the Supplier Directory. Writes are rejected before HTTP."""

from __future__ import annotations

import time
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from fastmcp import FastMCP
from mcpauth import MCPAuth
from pydantic import Field

from company_tools.auth import scope_rejection
from company_tools.config import Settings
from company_tools.errors import (
    INVENTORY_WRITE_FORBIDDEN,
    INVENTORY_WRITE_MESSAGE,
    UPSTREAM_ERROR,
    VALIDATION_ERROR,
    tool_error,
)
from company_tools.logging import log_invocation

TOOL_NAME = "query_inventory"
_WRITE_ACTIONS = {"update", "create", "delete", "write", "set", "adjust"}
_READ_ACTIONS = {"list", "get"}
_COUNTRIES = ("Colombia", "USA")
_CATEGORIES = (
    "carne",
    "verduras_y_hortalizas",
    "salsas_y_condimentos",
    "bebidas",
    "packaging",
    "productos_limpieza",
    "lacteos",
    "carbon_y_combustible",
)
_SAFE_DETAILS = {
    "Supplier not found",
    "Storage unavailable",
    "Stored supplier data is invalid",
}


def register(mcp: FastMCP, settings: Settings, mcp_auth: MCPAuth) -> None:

    @mcp.tool(
        name=TOOL_NAME,
        description=(
            "Read the approved catalog. The product owner approved the Supplier Directory "
            "as the substitute for an inventory service: this repository has no inventory "
            "HTTP API, and this tool does not read telemetry seed data. "
            "list calls GET /suppliers and may filter by country and category. "
            "get calls GET /suppliers/{supplier_id}. "
            "action update, or a quantity or stock input, is rejected with "
            "INVENTORY_WRITE_FORBIDDEN before any request is sent."
        ),
    )
    def query_inventory(
        action: Annotated[
            str | None,
            Field(
                description=(
                    "list or get. update, create, delete, write, set, and adjust are rejected."
                )
            ),
        ] = None,
        supplier_id: Annotated[
            str | None,
            Field(description="Supplier id from the directory. Required for get."),
        ] = None,
        country: Annotated[
            str | None,
            Field(description="List filter: Colombia or USA."),
        ] = None,
        category: Annotated[
            str | None,
            Field(
                description=(
                    "List filter: carne, verduras_y_hortalizas, salsas_y_condimentos, "
                    "bebidas, packaging, productos_limpieza, lacteos, or carbon_y_combustible."
                )
            ),
        ] = None,
        quantity: Annotated[
            int | None,
            Field(description="Write field. Any value is rejected. The catalog is read-only."),
        ] = None,
        stock: Annotated[
            int | None,
            Field(description="Write field. Any value is rejected. The catalog is read-only."),
        ] = None,
    ) -> dict[str, Any]:
        info = mcp_auth.auth_info
        scopes = tuple(info.scopes) if info is not None else ()
        client_id = info.client_id if info is not None and info.client_id else "unknown"
        return execute_inventory_tool(
            settings,
            action=action,
            supplier_id=supplier_id,
            country=country,
            category=category,
            quantity=quantity,
            stock=stock,
            client_id=client_id,
            scopes=scopes,
        )


def execute_inventory_tool(
    settings: Settings,
    *,
    action: str | None = None,
    supplier_id: str | None = None,
    country: str | None = None,
    category: str | None = None,
    quantity: int | None = None,
    stock: int | None = None,
    client_id: str = "unknown",
    scopes: tuple[str, ...] = (),
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        outcome = _outcome(
            settings,
            action=action,
            supplier_id=supplier_id,
            country=country,
            category=category,
            quantity=quantity,
            stock=stock,
            scopes=scopes,
            transport=transport,
        )
    except httpx.TimeoutException:
        outcome = tool_error(
            UPSTREAM_ERROR,
            "The suppliers API did not respond before the timeout.",
            TOOL_NAME,
        )
    except httpx.HTTPError:
        outcome = tool_error(
            UPSTREAM_ERROR,
            "The suppliers API request failed.",
            TOOL_NAME,
        )
    log_invocation(
        client_id=client_id,
        tool=TOOL_NAME,
        input_summary={
            "action": action,
            "supplier_id": supplier_id,
            "country": country,
            "category": category,
            "quantity": quantity,
            "stock": stock,
        },
        result="failure" if "error_code" in outcome else "success",
        error_code=outcome.get("error_code"),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return outcome


def _outcome(
    settings: Settings,
    *,
    action: str | None,
    supplier_id: str | None,
    country: str | None,
    category: str | None,
    quantity: int | None,
    stock: int | None,
    scopes: tuple[str, ...],
    transport: httpx.BaseTransport | None,
) -> dict[str, Any]:
    normalized = action.strip().lower() if isinstance(action, str) else None
    if normalized in _WRITE_ACTIONS or quantity is not None or stock is not None:
        return tool_error(INVENTORY_WRITE_FORBIDDEN, INVENTORY_WRITE_MESSAGE, TOOL_NAME)
    denied = scope_rejection(scopes, settings.inventory_scope, TOOL_NAME)
    if denied is not None:
        return denied
    if normalized not in _READ_ACTIONS:
        return tool_error(VALIDATION_ERROR, "action must be list or get.", TOOL_NAME)
    if country is not None and country not in _COUNTRIES:
        return tool_error(VALIDATION_ERROR, "country must be Colombia or USA.", TOOL_NAME)
    if category is not None and category not in _CATEGORIES:
        return tool_error(
            VALIDATION_ERROR,
            "category must be a supplier category from the directory.",
            TOOL_NAME,
        )
    if normalized == "get":
        if supplier_id is None or not supplier_id.strip().isdigit():
            return tool_error(
                VALIDATION_ERROR,
                "supplier_id must be the directory id.",
                TOOL_NAME,
            )
        return _send(
            settings,
            f"/suppliers/{quote(supplier_id.strip(), safe='')}",
            None,
            transport,
            many=False,
        )
    params = {
        key: value
        for key, value in (("country", country), ("category", category))
        if value
    }
    return _send(settings, "/suppliers", params or None, transport, many=True)


def _send(
    settings: Settings,
    path: str,
    params: dict[str, str] | None,
    transport: httpx.BaseTransport | None,
    *,
    many: bool,
) -> dict[str, Any]:
    url = f"{settings.incidents_api_base_url}{path}"
    headers = {"Authorization": f"Bearer {settings.incidents_api_token}"}
    timeout = httpx.Timeout(settings.incidents_timeout_seconds)
    with httpx.Client(timeout=timeout, transport=transport) as client:
        response = client.get(url, params=params, headers=headers)
    if response.status_code >= 400:
        return _http_error(response)
    try:
        body = response.json()
    except ValueError:
        return tool_error(
            UPSTREAM_ERROR,
            "The suppliers API returned a non-JSON body.",
            TOOL_NAME,
        )
    if many:
        if not isinstance(body, list):
            return tool_error(
                UPSTREAM_ERROR,
                "The suppliers API returned an unexpected body.",
                TOOL_NAME,
            )
        return {"tool": TOOL_NAME, "suppliers": body}
    if not isinstance(body, dict):
        return tool_error(
            UPSTREAM_ERROR,
            "The suppliers API returned an unexpected body.",
            TOOL_NAME,
        )
    return {"tool": TOOL_NAME, "supplier": body}


def _http_error(response: httpx.Response) -> dict[str, str]:
    detail = _safe_detail(response)
    if response.status_code == 404:
        return tool_error(UPSTREAM_ERROR, detail or "Supplier not found", TOOL_NAME)
    if response.status_code == 422:
        return tool_error(
            VALIDATION_ERROR,
            "The suppliers API rejected the query.",
            TOOL_NAME,
        )
    if response.status_code in {401, 403}:
        return tool_error(
            UPSTREAM_ERROR,
            "The suppliers API rejected the service credential.",
            TOOL_NAME,
        )
    if response.status_code >= 500:
        return tool_error(
            UPSTREAM_ERROR,
            detail or "The suppliers API is unavailable.",
            TOOL_NAME,
        )
    return tool_error(
        UPSTREAM_ERROR,
        f"The suppliers API returned {response.status_code}.",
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
    if isinstance(detail, str) and detail in _SAFE_DETAILS:
        return detail
    return None
