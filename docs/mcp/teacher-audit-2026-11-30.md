# MCP company tools: status audit (2026-11-30)

Prepared for the teacher. Covers the work on branch `feat/mcp-company-tools` and the live-setup status as of Monday, Nov 30, 2026, 7:06 PM (UTC-5).

## Summary

The code and documentation for the approved scope are done and pushed. The live setup is not finished. The Logto test token could not be obtained, so the live MCP checks (authorized calls, negative cases, Playground evidence) have not run. The project is not on `main`.

## Status by deliverable

| Deliverable | Status | Evidence |
|---|---|---|
| Incident create route, `POST /api/incidents` | Done in code and tests | `services/api/app/routers/incidents.py`; API tests: 12 passed |
| Incident status route, `PATCH /api/incidents/{id}/status` (only OPEN to CLOSED or DISCARDED) | Done in code and tests | Same; 409 for illegal transitions, 404 for missing IDs, 422 for invalid status |
| MCP tool for incidents (list, get, create, update) | Done in code and tests | `mcps/company-tools/company_tools/tools/incidents.py`; MCP tests: 21 passed |
| MCP catalog read via Supplier Directory (product-owner approved substitute for inventory) | Done in code and tests | `mcps/company-tools/company_tools/tools/inventory.py`; write attempts rejected before any HTTP call |
| Agent integration | Done in code and tests | Agent integration tests: 6 passed |
| Logto issuer | Configured, discovery verified | Issuer `https://45kwe2.logto.app/oidc`; discovery returns 200 and a JWKS URI |
| Logto API resource (audience and scopes) | Created by the user; identifier `https://mcp.test/mcp`, scopes `incidents.read`, `incidents.write`, `inventory.read` | Confirmed by the user |
| Test access token from Logto | **Blocked** | Logto returns `invalid_client` for App ID `wtuieo0it3wd6l48q49mi`, even after the secret was regenerated. A fresh app was requested but not confirmed. |
| Staff token for `INCIDENTS_API_TOKEN` | **Not done** | Needs a staff email and password entered by the user |
| Live MCP run with authorized and negative-case evidence | **Not done** | Depends on the two tokens above |
| Playground validation with screenshots | **Not done** | Needs a public Codespace and the live MCP server |
| PR #52 test-plan items for live checks | Unchecked | Waiting on evidence |
| Merge to `main` | **Not done** | Requires explicit authorization |

## Git state

- Branch: `feat/mcp-company-tools`, at commit `ab644ae` ("Add approved incident writes and supplier catalog reads."), pushed to origin, in sync.
- Pull request: [#52](https://github.com/robertoaferreira111-hue/Brasaland-Monorepo/pull/52).
- Untracked files, not committed and not part of this work: `.project_instructions/MCP Server_ Connecting Your Agent to the Company's Tools.png` and `.project_instructions/README (3).md`.
- Git-ignored local files: `mcps/company-tools/.env` (holds configuration), and a root `.env/` folder with a file named `local` that was not reviewed.

## Security incident

- **The Logto App secret was pasted into the chat during troubleshooting.** It must be treated as exposed. The user should regenerate or delete it in Logto. A fresh Machine-to-machine app was the next step, and the old secret should be revoked.
- The App ID `wtuieo0it3wd6l48q49mi` is not a secret.
- No token or staff password was pasted into the chat.

## Root causes and risks

1. **Logto token request.** The script and the curl command send credentials correctly. The app's credentials are rejected, so the app or its secret is the issue. Possible causes: the app was not the one intended, the secret was not the current one, or the app is not enabled. This has not been resolved.
2. **Shell paste errors.** On zsh, `read -p` is not valid. Earlier attempts therefore sent an empty secret. A Python script (`~/brasaland-get-token.py`) replaces that flow.
3. **Missing staff token.** The MCP server will not start until `INCIDENTS_API_TOKEN` is set in `mcps/company-tools/.env`.
4. **Local API.** The incidents API runs locally on port 8000. Its Redis broker is not reachable, which the startup log reports. This does not affect the login route.

## Next steps, in order

1. Revoke or regenerate the exposed App secret in Logto.
2. Create a fresh Machine-to-machine app, assign the `Brasaland company tools` resource with the three scopes, and run `python3 ~/brasaland-get-token.py` with its App ID and secret.
3. Log in to the incidents API as a staff user, save the token to `~/brasaland-incidents-token.txt`, and set `INCIDENTS_API_TOKEN` in `mcps/company-tools/.env` without printing it.
4. Start the MCP server, verify `/health`, protected-resource metadata, and `tools/list`, then run the authorized and negative cases.
5. Open a Codespace from `feat/mcp-company-tools`, run the Playground steps, and save screenshots under `docs/mcp/evidence/`.
6. Tick the PR #52 live test-plan items only after evidence exists.
7. Merge to `main` only after the user authorizes it.
