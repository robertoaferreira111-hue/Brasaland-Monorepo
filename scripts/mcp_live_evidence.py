#!/usr/bin/env python3
"""Write redacted live MCP checks to docs/mcp/evidence/. Reads token from a file path only."""

from __future__ import annotations

import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOGTO_TENANT = os.environ.get("LOGTO_TENANT", "obyc6d")
LOGTO_OIDC_BASE = f"https://{LOGTO_TENANT}.logto.app/oidc"
LOGTO_TOKEN_URL = f"{LOGTO_OIDC_BASE}/token"
LOGTO_RESOURCE = "https://mcp.test/mcp"
LOGTO_SCOPE = "incidents.read incidents.write inventory.read"

ROOT = Path(__file__).resolve().parents[1]

CREDS_CANDIDATES = (
    lambda: Path(os.environ["LOGTO_CREDS_FILE"]) if os.environ.get("LOGTO_CREDS_FILE") else None,
    lambda: ROOT / ".env" / "logto",
    lambda: Path.home() / ".brasaland-logto.env",
    lambda: ROOT / ".env" / "local",
)
EVIDENCE = ROOT / "docs" / "mcp" / "evidence"
PUBLIC_BASE = os.environ.get(
    "MCP_PUBLIC_BASE",
    "https://bug-free-enigma-vpjpr96vv47295q-8080.app.github.dev",
)
TOKEN_FILE = Path(
    os.environ.get("LOGTO_TOKEN_FILE", os.path.expanduser("~/brasaland-mcp-token.txt"))
)


def _get(url: str, token: str | None = None) -> tuple[int, str]:
    req = urllib.request.Request(url)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, (exc.read() or b"").decode()


def _post_mcp(method: str, token: str | None = None) -> tuple[int, dict | str]:
    url = f"{PUBLIC_BASE.rstrip('/')}/mcp"
    params: dict = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    }
    name = None
    if method == "tools/call":
        name = "query_inventory"
        params["name"] = name
        params["arguments"] = {"action": "update", "product_id": "test"}
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "mcp-protocol-version": "2026-07-28",
        "mcp-method": method,
    }
    if name:
        headers["mcp-name"] = name
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as exc:
        raw = (exc.read() or b"").decode()
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw
    try:
        return 200, json.loads(raw)
    except json.JSONDecodeError:
        return 200, raw


def _load_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def _resolve_logto_creds() -> tuple[dict[str, str], Path | None]:
    """First file that defines LOGTO_APP_ID and LOGTO_APP_SECRET wins."""
    for factory in CREDS_CANDIDATES:
        path = factory()
        if path is None or not path.is_file():
            continue
        values = _load_env_file(path)
        if values.get("LOGTO_APP_ID") and values.get("LOGTO_APP_SECRET"):
            return values, path
    merged: dict[str, str] = {}
    source: Path | None = None
    for factory in CREDS_CANDIDATES:
        path = factory()
        if path is None or not path.is_file():
            continue
        values = _load_env_file(path)
        for key in ("LOGTO_APP_ID", "LOGTO_APP_SECRET", "LOGTO_ACCESS_TOKEN"):
            if values.get(key) and not merged.get(key):
                merged[key] = values[key]
                source = path
    return merged, source


def _import_manual_access_token() -> bool:
    """Use LOGTO_ACCESS_TOKEN from .env/logto when M2M fetch fails (Playground JWT)."""
    if TOKEN_FILE.is_file() and TOKEN_FILE.stat().st_size >= 20:
        return True
    creds, _ = _resolve_logto_creds()
    manual = (creds.get("LOGTO_ACCESS_TOKEN") or os.environ.get("LOGTO_ACCESS_TOKEN", "")).strip()
    if len(manual) < 20:
        return False
    TOKEN_FILE.write_text(manual, encoding="utf-8")
    TOKEN_FILE.chmod(0o600)
    return True


def _fetch_logto_token(app_id: str, secret: str) -> tuple[bool, str]:
    body = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "resource": LOGTO_RESOURCE,
            "scope": LOGTO_SCOPE,
        }
    ).encode()
    req = urllib.request.Request(LOGTO_TOKEN_URL, data=body)
    credentials = base64.b64encode(f"{app_id}:{secret}".encode()).decode()
    req.add_header("Authorization", "Basic " + credentials)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        data = json.loads(exc.read() or b"{}")
        return False, json.dumps({k: v for k, v in data.items() if k != "access_token"})
    token = data.get("access_token")
    if not token:
        return False, json.dumps({k: v for k, v in data.items() if k != "access_token"})
    TOKEN_FILE.write_text(token, encoding="utf-8")
    TOKEN_FILE.chmod(0o600)
    return True, "token saved"


def _maybe_fetch_token() -> None:
    if TOKEN_FILE.is_file() and TOKEN_FILE.stat().st_size >= 20:
        return
    creds, source = _resolve_logto_creds()
    app_id = creds.get("LOGTO_APP_ID") or os.environ.get("LOGTO_APP_ID", "")
    secret = creds.get("LOGTO_APP_SECRET") or os.environ.get("LOGTO_APP_SECRET", "")
    if not app_id or not secret:
        return
    ok, detail = _fetch_logto_token(app_id, secret)
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / "logto-token-fetch.json").write_text(
        json.dumps(
            {
                "ok": ok,
                "creds_source": str(source) if source else None,
                "detail": detail if not ok else "token saved",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    _import_manual_access_token()
    _maybe_fetch_token()
    issuer_url = f"{LOGTO_OIDC_BASE}/.well-known/openid-configuration"
    status, discovery = _get(issuer_url)
    summary = {
        "discovery_http_status": status,
        "issuer_host": f"{LOGTO_TENANT}.logto.app",
        "jwks_uri_present": "jwks_uri" in discovery,
    }
    (EVIDENCE / "issuer-discovery-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n",
        encoding="utf-8",
    )

    for path, name in (
        ("/health", "codespace-public-health.json"),
        ("/.well-known/oauth-protected-resource/mcp", "codespace-protected-resource.json"),
    ):
        code, body = _get(f"{PUBLIC_BASE.rstrip('/')}{path}")
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = body[:500]
        (EVIDENCE / name).write_text(
            json.dumps({"http_status": code, "public_host": PUBLIC_BASE, "body": parsed}, indent=2)
            + "\n",
            encoding="utf-8",
        )

    code, missing = _post_mcp("tools/list")
    redacted_missing = missing if isinstance(missing, dict) else {"raw_prefix": str(missing)[:200]}
    (EVIDENCE / "auth-missing-token-tools-list.json").write_text(
        json.dumps({"http_status": code, "public_host": PUBLIC_BASE, "body": redacted_missing}, indent=2) + "\n",
        encoding="utf-8",
    )

    if not TOKEN_FILE.is_file() or TOKEN_FILE.stat().st_size < 20:
        (EVIDENCE / "live-authenticated-checks.json").write_text(
            json.dumps(
                {
                    "status": "skipped",
                    "reason": (
                        f"No access token at {TOKEN_FILE}. Fix .env/logto (APP_ID + SECRET for auto-fetch) "
                        "or set LOGTO_ACCESS_TOKEN to a JWT from Logto Console, then re-run."
                    ),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        creds, source = _resolve_logto_creds()
        manual = (creds.get("LOGTO_ACCESS_TOKEN") or "").strip()
        if manual and len(manual) < 20:
            print(
                "LOGTO_ACCESS_TOKEN in .env/logto is too short — paste the full JWT from Logto (eyJ...).",
            )
        elif not manual:
            print(
                "No access token. Paste JWT into .env/logto as LOGTO_ACCESS_TOKEN= "
                "or into ~/brasaland-mcp-token.txt, then re-run.",
            )
        print("Wrote redacted evidence. Logto token missing — authenticated checks skipped.")
        return 0

    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    code, listed = _post_mcp("tools/list", token=token)
    if isinstance(listed, dict):
        tools = listed.get("result", {}).get("tools") if isinstance(listed.get("result"), dict) else []
        tool_names = [t.get("name") for t in tools] if isinstance(tools, list) else []
    else:
        tool_names = []
    (EVIDENCE / "tools-list-redacted.json").write_text(
        json.dumps(
            {
                "http_status": code,
                "public_host": PUBLIC_BASE,
                "tool_names": tool_names,
                "note": "No bearer token stored in this file.",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    code, inv_write = _post_mcp("tools/call", token=token)
    body = inv_write if isinstance(inv_write, dict) else {"raw_prefix": str(inv_write)[:300]}
    if isinstance(body, dict):

        def _strip(obj: object) -> object:
            if isinstance(obj, dict):
                return {k: _strip(v) for k, v in obj.items() if k not in ("access_token", "authorization")}
            if isinstance(obj, list):
                return [_strip(x) for x in obj]
            return obj

        body = _strip(body)
    (EVIDENCE / "inventory-write-forbidden-redacted.json").write_text(
        json.dumps({"http_status": code, "public_host": PUBLIC_BASE, "body": body}, indent=2) + "\n",
        encoding="utf-8",
    )
    (EVIDENCE / "live-authenticated-checks.json").write_text(
        json.dumps({"status": "ok", "public_host": PUBLIC_BASE}, indent=2) + "\n",
        encoding="utf-8",
    )
    print("Wrote redacted live evidence including authenticated checks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())