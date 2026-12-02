# Logto token blocker (2026-12-01)

## Resolved (2026-12-01, tenant `obyc6d`)

- `scripts/logto_provision_mcp_resource.py` created API resource `https://mcp.test/mcp`, scopes, M2M role, and minted an access token (see `live-authenticated-checks.json`).
- `MCP_AUTH_ISSUER` is `https://obyc6d.logto.app/oidc` locally and on Codespace.
- Playground: use bearer JWT from `~/brasaland-mcp-token.txt` (or re-run provision / evidence scripts).

## Historical blocker

Earlier token requests hit tenant `45kwe2` while the M2M app lived in `obyc6d` → `invalid_client`. After alignment, missing API resource → `invalid_target` until provision ran.

## If token minting fails again

1. Confirm `.env/logto` has M2M **App ID** and **App secret** for tenant **obyc6d**.
2. Grant the app **Logto Management API access** (scope `all`) if you need `logto_provision_mcp_resource.py`.
3. Run `python3 scripts/logto_provision_mcp_resource.py` or `python3 scripts/mcp_live_evidence.py`.
4. Complete Playground with the same bearer token.

## What is already evidenced without Logto

Public Codespace `/health`, protected-resource metadata, Logto issuer discovery, and `AUTH_MISSING_TOKEN` on `tools/list` are in sibling JSON files in this directory.