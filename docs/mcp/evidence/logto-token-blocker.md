# Logto token blocker (2026-12-01)

Authenticated MCP live checks and Playground tool discovery are blocked until a Logto M2M token can be minted.

## Observed error

`python3 ~/brasaland-get-token.py` with App ID `wtuieo0it3wd6l48q49mi` returns:

```json
{
  "error": "invalid_client",
  "error_description": "invalid client wtuieo0it3wd6l48q49mi"
}
```

`~/brasaland-mcp-token.txt` remains empty (0 bytes).

## Fix in Logto Console

1. Revoke or delete the exposed machine-to-machine app secret (if it was ever pasted into chat).
2. Create a **new** Machine-to-machine application.
3. Grant access to API resource indicator `https://mcp.test/mcp` with scopes `incidents.read`, `incidents.write`, `inventory.read`.
4. Copy **App ID** and **current** App secret into `~/.brasaland-logto.env` (see `scripts/brasaland-logto.env.example`, mode `600`).
5. From repo root: `python3 scripts/mcp_live_evidence.py` — this fetches the token and writes redacted authenticated evidence.

Then complete Playground with the same bearer token.

## What is already evidenced without Logto

Public Codespace `/health`, protected-resource metadata, Logto issuer discovery, and `AUTH_MISSING_TOKEN` on `tools/list` are in sibling JSON files in this directory.