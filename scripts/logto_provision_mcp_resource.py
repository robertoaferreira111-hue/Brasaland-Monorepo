#!/usr/bin/env python3
"""Ensure Logto tenant has MCP API resource + M2M role; mint MCP access token (optional).

Reads LOGTO_APP_ID / LOGTO_APP_SECRET from .env/logto (same as mcp_live_evidence.py).
Requires the M2M app to have Logto Management API access (built-in M2M role with scope all).

Does not print secrets or access tokens.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TENANT = os.environ.get("LOGTO_TENANT", "obyc6d")
OIDC = f"https://{TENANT}.logto.app/oidc"
MGMT = f"https://{TENANT}.logto.app/api"
MCP_INDICATOR = "https://mcp.test/mcp"
SCOPES = ("incidents.read", "incidents.write", "inventory.read")
ROLE_NAME = "Brasaland MCP"
TOKEN_FILE = Path(os.environ.get("LOGTO_TOKEN_FILE", os.path.expanduser("~/brasaland-mcp-token.txt")))


def _load_creds() -> tuple[str, str]:
    path = ROOT / ".env" / "logto"
    if not path.is_file():
        sys.exit(f"Missing {path}")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip()
    app_id = values.get("LOGTO_APP_ID", "")
    secret = values.get("LOGTO_APP_SECRET", "")
    if not app_id or not secret:
        sys.exit("LOGTO_APP_ID and LOGTO_APP_SECRET required in .env/logto")
    return app_id, secret


def _post_token(app_id: str, secret: str, resource: str, scope: str = "") -> dict:
    body: dict[str, str] = {"grant_type": "client_credentials", "resource": resource}
    if scope:
        body["scope"] = scope
    req = urllib.request.Request(
        f"{OIDC}/token",
        data=urllib.parse.urlencode(body).encode(),
        headers={
            "Authorization": "Basic " + base64.b64encode(f"{app_id}:{secret}".encode()).decode(),
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _api(method: str, path: str, token: str, data: object = None) -> tuple[int, object]:
    url = f"{MGMT}{path}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    payload = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(data).encode()
    req = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read() or b""
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = raw.decode()[:500]
        return exc.code, body


def _ensure_resource(mgmt_token: str) -> dict:
    code, resources = _api("GET", "/resources", mgmt_token)
    if code != 200 or not isinstance(resources, list):
        sys.exit(f"List resources failed ({code}): {resources}")
    for resource in resources:
        if resource.get("indicator") == MCP_INDICATOR:
            return resource
    code, created = _api(
        "POST",
        "/resources",
        mgmt_token,
        {"name": "Brasaland MCP", "indicator": MCP_INDICATOR, "accessTokenTtl": 3600},
    )
    if code not in (200, 201) or not isinstance(created, dict):
        sys.exit(f"Create resource failed ({code}): {created}")
    return created


def _ensure_scopes(mgmt_token: str, resource: dict) -> dict:
    resource_id = resource["id"]
    existing = {s.get("name") for s in (resource.get("scopes") or [])}
    for name in SCOPES:
        if name in existing:
            continue
        code, _ = _api(
            "POST",
            f"/resources/{resource_id}/scopes",
            mgmt_token,
            {"name": name, "description": f"MCP {name}"},
        )
        if code not in (200, 201):
            print(f"warning: scope {name} create returned {code}", file=sys.stderr)
    code, resources = _api("GET", "/resources", mgmt_token)
    if code == 200 and isinstance(resources, list):
        for item in resources:
            if item.get("indicator") == MCP_INDICATOR:
                return item
    return resource


def _ensure_role_and_assign(mgmt_token: str, resource: dict, app_id: str) -> None:
    code, roles = _api("GET", "/roles?type=MachineToMachine", mgmt_token)
    role = None
    if code == 200 and isinstance(roles, list):
        for item in roles:
            if item.get("name") == ROLE_NAME:
                role = item
                break
    if role is None:
        code, role = _api(
            "POST",
            "/roles",
            mgmt_token,
            {"name": ROLE_NAME, "description": "MCP company tools", "type": "MachineToMachine"},
        )
        if code not in (200, 201) or not isinstance(role, dict):
            sys.exit(f"Create M2M role failed ({code}): {role}")
    role_id = role["id"]
    scope_ids = [s["id"] for s in resource.get("scopes", []) if s.get("name") in SCOPES]
    if scope_ids:
        _api("POST", f"/roles/{role_id}/scopes", mgmt_token, {"scopeIds": scope_ids})
    _api("POST", f"/applications/{app_id}/roles", mgmt_token, {"roleIds": [role_id]})


def main() -> int:
    app_id, secret = _load_creds()
    try:
        mgmt = _post_token(app_id, secret, MGMT, "all")
    except urllib.error.HTTPError as exc:
        detail = (exc.read() or b"").decode()[:400]
        print(
            "Management API token failed. In Logto Console assign this M2M app the "
            '"Logto Management API access" role (scope all), then re-run.',
            file=sys.stderr,
        )
        print(detail, file=sys.stderr)
        return 1
    mgmt_token = mgmt.get("access_token")
    if not mgmt_token:
        print("No management access_token; check M2M Management API role assignment.", file=sys.stderr)
        return 1

    resource = _ensure_resource(mgmt_token)
    resource = _ensure_scopes(mgmt_token, resource)
    _ensure_role_and_assign(mgmt_token, resource, app_id)

    try:
        mcp = _post_token(app_id, secret, MCP_INDICATOR, " ".join(SCOPES))
    except urllib.error.HTTPError as exc:
        print("MCP resource token failed:", (exc.read() or b"").decode()[:400], file=sys.stderr)
        return 1
    access = mcp.get("access_token")
    if not access:
        print("Token response missing access_token.", file=sys.stderr)
        return 1
    TOKEN_FILE.write_text(access, encoding="utf-8")
    TOKEN_FILE.chmod(0o600)
    print(f"OK: MCP API resource ready on {TENANT}; token saved to {TOKEN_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())