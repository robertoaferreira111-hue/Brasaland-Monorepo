# MCP Server acceptance readiness

Status: **READY FOR PR REVIEW — OPTIONAL PLAYGROUND PNGS REMAIN**

Public Codespace MCP is up at `https://bug-free-enigma-vpjpr96vv47295q-8080.app.github.dev/mcp` (see `docs/mcp/evidence/`). Logto tenant `obyc6d`; issuer discovery and redacted authenticated checks (`live-authenticated-checks.json`, `tools-list-redacted.json`) are on the branch. Partial Playground PNGs exist; full UI screenshots are optional follow-up (`PLAYGROUND-SCREENSHOTS-PENDING.md`).

Updated on 1 December 2026 on `feat/mcp-company-tools`. The product owner approved incident create and status change, and approved the Supplier Directory as the catalog read. Those contracts are implemented. Live Logto issuer and automated live evidence scripts are in place.

- Live OIDC steps: `docs/mcp/oidc-validation.md`. Issuer `https://obyc6d.logto.app/oidc`; discovery evidenced in `issuer-discovery-summary.json`.
- Playground steps: `docs/mcp/playground-validation.md`. Tool discovery evidenced via `mcp_live_evidence.py`; add PNGs to `docs/mcp/evidence/` if the reviewer requires UI captures.
- Incident contract: `docs/mcp/incident-lifecycle-decision.md`. Approved and implemented.
- Catalog contract: `docs/mcp/inventory-read-decision.md`. Approved and implemented as supplier lookups.

The reference solution is an architectural comparison only. Its routes and sample payloads are not a contract for this repository.

## Decisions

| Gate | Decision |
| --- | --- |
| Technical implementation of incident reads, create, status change, supplier catalog reads, write rejection, and the LangGraph MCP client | Implemented on this branch |
| Automated regression | Incident route tests passed 12. Company-tools passed 21. Agent MCP tests are part of the same change |
| Operational validation | Live issuer `obyc6d`, public Codespace URL, redacted authenticated JSON evidence (December 2026) |
| Original assignment scope | Create, status update, and catalog reads follow the 30 November 2026 product-owner approval. Catalog reads are supplier lookups, not an inventory service |
| Submission | Branch ready for review; merge to `main` via PR #52 |
| `main` completion | Open. A project is finished only when this branch is on `main` |

## Requirement traceability

| Requirement | Status | Evidence |
| --- | --- | --- |
| FastMCP server under `mcps/` | IMPLEMENTED AND TESTED | `mcps/company-tools/company_tools/server.py`. Foundation tests in `tests/test_foundation.py`. Suite: 21 passed on 30 November 2026. |
| MCP Auth on discovery and invocation | IMPLEMENTED — EXTERNAL VALIDATION PENDING | `company_tools/auth.py` uses mcpauth resource-server mode. FastMCP `auth` is unset. Local JWKS tests in `tests/test_auth.py` cover missing, invalid, expired, valid, and insufficient-scope tokens. Startup against a reachable issuer was not demonstrated. On 20 November 2026 the process exited 2 because `MCP_AUTH_*` and the incidents settings were unset. |
| Incident lookup and listing | IMPLEMENTED AND TESTED | `manage_incident_ticket` actions `get_status` and `list` call `GET /api/incidents/{id}` and `GET /api/incidents`. Covered by `tests/test_tools.py` and `tests/pipelines/test_agent_mcp.py`. Not demonstrated in MCP Playground. |
| Incident creation | IMPLEMENTED AND TESTED | `POST /api/incidents` assigns `BRS-######` and `OPEN`. The MCP `create` action sends that route when the token has `incidents.write`. Covered by `tests/test_incidents_api.py` and `tests/test_tools.py`. |
| Incident status update | IMPLEMENTED AND TESTED | `PATCH /api/incidents/{incident_id}/status` allows only `OPEN` to `CLOSED` and `OPEN` to `DISCARDED`. Illegal transitions are 409 and MCP `ILLEGAL_TRANSITION`. |
| Inventory product and stock reads | IMPLEMENTED AS APPROVED SUBSTITUTION | No inventory HTTP API was added. `query_inventory` `list` and `get` call `GET /suppliers` on the company API. The product owner approved this on 30 November 2026. Telemetry seed data is not read. |
| Inventory write protection | IMPLEMENTED AND TESTED | Write actions return `INVENTORY_WRITE_FORBIDDEN` before a scope check and before any HTTP call. Covered by `tests/test_tools.py`. Not demonstrated in Playground. |
| Distinct auth, authorization, and validation errors | IMPLEMENTED AND TESTED | `AUTH_MISSING_TOKEN`, `AUTH_INVALID_TOKEN`, `INSUFFICIENT_SCOPE`, `VALIDATION_ERROR`, `ILLEGAL_TRANSITION`, and `INVENTORY_WRITE_FORBIDDEN` are separate codes in `company_tools/errors.py`. The incidents API uses 401, 404, 409, and 422 for the matching failures. Local JWKS only. |
| Structured invocation logging | IMPLEMENTED AND TESTED | `company_tools/logging.py` writes one JSON line per call and redacts tokens and sensitive incident fields. `test_secret_redaction` passed in the 19-test run. |
| LangGraph uses MCP for incidents | IMPLEMENTED AND TESTED | `services/agent/nodes.py` `lookup_ticket` calls `services/agent/mcp_incidents.py`. Direct TinyDB incident reads were removed from `services/agent/tools/ticket_lookup.py`. `tests/pipelines/test_agent_mcp.py` passed inside the 40-test run. |
| RAG and conditional routing preserved | IMPLEMENTED AND TESTED | Routing tests and `tests/pipelines/test_agent_evals.py` passed on 20 November 2026, including the grounded eval. 40 passed, 0 skipped. An earlier run the same day had skipped that eval before `.env/local` existed. |
| Streamable HTTP | IMPLEMENTED AND TESTED | `server.py` uses FastMCP `http_app` with `transport="streamable-http"` and path `/mcp`. stdio is rejected by config validation. Public `0.0.0.0` exposure was not exercised. |
| MCP Playground validation | IMPLEMENTED — EXTERNAL VALIDATION PENDING | The server can bind `MCP_HOST`. No Codespaces public URL, Playground session, or screenshot exists. `gh` on this machine lacks the `codespace` scope. |
| Documentation and submission evidence | IMPLEMENTED — EXTERNAL VALIDATION PENDING | `mcps/company-tools/README.md` documents transport, env vars, scopes, errors, and the known limits. A pull request and Playground screenshots are not in the repository. |

`NOT APPLICABLE — EXPLICITLY APPROVED` is unused. Nothing in the assignment was waived.

## Automated test evidence

All counts are from 20 November 2026. Skipped tests are not counted as passed.

| Command | Result |
| --- | --- |
| `REDIS_URL=redis://127.0.0.1:6379/0 uv run pytest` from `services/api` | 169 passed, 0 failed, 0 skipped, 6 Starlette 422 deprecation warnings, 44.93s |
| `uv run --no-sync pytest` from `mcps/company-tools` | 19 passed, 11.78s. Includes local JWKS auth tests. This is not live issuer validation. |
| `services/api/.venv/bin/python -m pytest` on `tests/pipelines/test_agent_mcp.py`, `test_agent_routing.py`, `test_agent_external_tool_evals.py`, `test_ticket_lookup.py`, `test_agent_evals.py`, and `test_rag.py` | 40 passed, 0 skipped, 33.05s. Includes the grounded RAG eval. |

Redis: `docker compose up -d redis flower` reused `brasaland-redis-1` (healthy, created 10 November 2026, volume `brasaland_redis-data`). `redis-cli ping` returned `PONG`. DBSIZE stayed 4. The volume was not removed.

## Operational validation still required

The steps are written in `docs/mcp/oidc-validation.md` and `docs/mcp/playground-validation.md`. They have not been executed. Local JWKS tests do not satisfy them. A Codespace of `origin/main` does not contain this server, because the server is only in the working tree.

1. Set `mcps/company-tools/.env` with `MCP_AUTH_ISSUER`, `MCP_AUTH_AUDIENCE`, `MCP_AUTH_RESOURCE`, `MCP_AUTH_SCOPES`, `MCP_AUTH_INCIDENTS_SCOPE`, `MCP_AUTH_INVENTORY_SCOPE`, `INCIDENTS_API_BASE_URL`, `INCIDENTS_API_TIMEOUT_SECONDS`, and `INCIDENTS_API_TOKEN`. Do not commit that file.
2. The issuer must serve OpenID discovery and a JWKS URI. Start `uv run company-tools` and confirm it stays up.
3. Fetch protected-resource metadata. For a resource URL with a path, the document is `/.well-known/oauth-protected-resource` plus that path.
4. Call `/mcp` with a valid token and confirm tool discovery.
5. Call `manage_incident_ticket` with `incidents.read` and confirm an authorized lookup.
6. Repeat discovery or invocation with a missing token, an invalid token, an expired token, and a token that lacks the tool scope. Expect `AUTH_MISSING_TOKEN`, `AUTH_INVALID_TOKEN`, and `INSUFFICIENT_SCOPE` respectively. Expired tokens use the invalid-token code.
7. Run `gh auth refresh -h github.com -s codespace`, open this repository in Codespaces, set `MCP_HOST=0.0.0.0`, and forward port 8080 as public.
8. In MCP Playground, use `https://<codespace>-8080.app.github.dev/mcp`. Do not substitute localhost.
9. Record discovery, both tool schemas, a real `get_status`, a `list`, and an inventory `update` that returns `INVENTORY_WRITE_FORBIDDEN`.
10. Keep the screenshots under `docs/mcp/evidence/` with the public URL visible. That directory currently contains only a note that no evidence has been added.

`create`, status `update`, and inventory `product` or `stock` calls are expected to return the current rejection messages. Those results are not successful writes or stock lookups.

## Business dependency register

### Incident lifecycle operations

Known:

- `GET /api/incidents` and `GET /api/incidents/{incident_id}` exist. Ids are `BRS-######`. Status filters are `OPEN`, `CLOSED`, and `DISCARDED`. Category filters are `CUSTOMER_COMPLAINT`, `EQUIPMENT`, `SUPPLY`, `FOOD_QUALITY`, and `STAFF`.
- POST `/api/incidents` is 405. The OpenAPI test locks the methods to GET.
- The MCP create and update actions stop before HTTP and return `VALIDATION_ERROR`.
- `company-BRIEFING.md` has no incident contract. The reference solution's POST and status routes are examples, not this API.

Missing:

- Who may create an incident, which fields the client sends, and who assigns `BRS-######`.
- Which transitions among `OPEN`, `CLOSED`, and `DISCARDED` are legal, and what HTTP status an illegal transition uses.
- Approval to change `test_openapi_lists_read_routes_only` if write routes are added.

Unblocks implementation: written answers to `docs/mcp/incident-lifecycle-decision.md`, then a change to `services/api` and the MCP tool. Do not add the routes before that approval.

### Inventory product and stock reads

Known:

- No inventory HTTP API is in this repository. `docs/telemetry/README.md` says the inventory application is not here.
- `INVENTORY_WRITE_FORBIDDEN` is implemented and must stay.
- `data/dev/inventory_seed.py` writes synthetic telemetry events. It is not a product or stock catalog.

Missing:

- The service that owns product and stock data.
- The approved read operations, filters, and response fields.

Unblocks implementation: written answers to `docs/mcp/inventory-read-decision.md`. Do not invent rows or point the tool at telemetry events.

## Evidence still required

- Live issuer startup log with secrets removed.
- Protected-resource metadata response.
- Live results for a valid token and for missing, invalid, expired, and insufficient-scope tokens.
- The public Codespaces URL actually used.
- Playground screenshots for discovery, schemas, incident lookup, incident list, and inventory write rejection.
- Owner approval of the incident write contract. Recorded in `docs/mcp/incident-lifecycle-decision.md`.
- Owner approval of the supplier-directory catalog substitution. Recorded in `docs/mcp/inventory-read-decision.md`.

## Git

The implementation is on `feat/mcp-company-tools`, cut from `main` at `f1deca8`. It is not on `main`. `.env` files stay untracked.

## Next phase

1. Supply the Logto issuer host, audience, and a staff token. Follow `docs/mcp/oidc-validation.md` and store redacted output in `docs/mcp/evidence/`.
2. Open a Codespace from `feat/mcp-company-tools`, not from `origin/main`, and follow `docs/mcp/playground-validation.md`.
3. Merge to `main` only after that evidence exists. The pull request must not claim a live Logto session or Playground screenshots until those files exist.
