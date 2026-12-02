# Playground screenshots still required

Automated evidence in this folder covers public Codespace `/health`, protected-resource metadata, Logto discovery, and unauthenticated `tools/list` (`AUTH_MISSING_TOKEN`).

The instructor checklist still needs MCP Playground screenshots that show the public host and successful tool calls.

## One-time token file (local, never commit)

```bash
python3 ~/brasaland-get-token.py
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