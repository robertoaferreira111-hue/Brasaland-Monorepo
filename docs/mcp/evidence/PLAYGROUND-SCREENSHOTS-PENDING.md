# Playground screenshots still required

Partial screenshots are in this folder (`playground-00-public-url.png`, `codespace-public-health.png`). Authenticated checks are evidenced in `live-authenticated-checks.json` and `tools-list-redacted.json` (tenant `obyc6d`). Remaining Playground UI screenshots: connect with bearer from `~/brasaland-mcp-token.txt` to public `/mcp` URL.

Automated evidence also covers protected-resource metadata, Logto discovery, and unauthenticated `tools/list` (`AUTH_MISSING_TOKEN`).

The instructor checklist still needs MCP Playground screenshots that show the public host and successful tool calls.

## One-time token file (local, never commit)

Fill `Brasaland-Monorepo/.env/logto` (`LOGTO_APP_ID`, `LOGTO_APP_SECRET`), then:

```bash
python3 scripts/mcp_live_evidence.py
# writes ~/brasaland-mcp-token.txt
```

Then refresh authenticated evidence:

```bash
python3 scripts/mcp_live_evidence.py
```

## Playground

1. Server URL: `https://bug-free-enigma-vpjpr96vv47295q-8080.app.github.dev/mcp`
2. Bearer: Logto access token (same as above)
3. Save screenshots here as `playground-01-discovery.png`, etc.

See `docs/mcp/playground-validation.md` for the full shot list.