# WebSocket chat streaming — Phase 0 preflight

Date: 2026-12-22. Base: `main` at `11edd09a93dab1fe11992ee7dcd6987dd0b1a9db`.
This record is the only repository change in Phase 0. No feature code is included.

Authoritative sources used: Part 2 BRIEFING field and event names; assignment
branch `feature/websocket-chat`; `AGENTS.md`; source, tests, CI, and local
runtime. Unverifiable items are marked UNKNOWN.

## Gate

| Item | Result | Evidence |
| --- | --- | --- |
| Working tree clean | Pass | `git status --porcelain` empty on `main` before this file |
| Local `main` matches `origin/main` after fetch | Pass | Both `11edd09a93dab1fe11992ee7dcd6987dd0b1a9db` |
| Part 1 SSE disconnect-cleanup fix on `main` | Pass | `6b0ae00` is not an ancestor of `main`. Equivalent content is `ffb94c4` (“Make the SSE disconnect test close the socket on Linux.”), merged by PR #63 as `11edd09`. Trees of `6b0ae00` and `ffb94c4` are identical (`34b7e0e53551befeebeb9f686d6c3829173ab8c0`). |
| Latest CI on `main` green, including rfp-intake | Pass | Guardrail acceptance `50992741379` success; Agent memory acceptance `50992741206` success; RFP intake acceptance `50992741229` success, jobs `rfp-intake` and `rfp-backoffice`. Combined commit-status API was `pending` with `total_count` 0; check-runs were success. |
| Existing `feature/websocket-chat` descends from current `main` | Pass | No local or remote `feature/websocket-chat` |

## 1. Invocation path

`POST /agent/query` is the HTTP entry. `agent_query` builds a payload and calls
`agent_graph.invoke`. The route has no auth dependency.

- `services/api/app/routers/agent.py` lines 119–155
- Router mounted at `services/api/app/main.py` line 135
- Graph compile and nodes: `services/agent/graph.py` lines 98–146
- `GET /agent/sessions/{session_id}/guardrails`: `services/api/app/routers/agent.py` lines 158–166

No UI calls `/agent/query`. The backoffice manuals page calls `POST /knowledge/query`
with `auth: false` and the salesperson prompt, not `manager_support`.

- `uis/backoffice/app/knowledge/page.tsx` lines 1–12
- `uis/backoffice/components/KnowledgeQuery.tsx` lines 1–20
- `uis/backoffice/services/knowledge.ts` lines 4–20
- `services/api/app/routers/knowledge.py` lines 59–69
- Header links: `uis/backoffice/components/SiteHeader.tsx` lines 29–35 (no chat page)

`manager_support` identity is the system prompt in
`services/agent/harness/system_prompt.py` lines 1–7, passed from
`services/agent/nodes.py` lines 246–257.

## 2. Token streaming

The graph calls the model through synchronous `urllib` `POST .../chat/completions`.
The request body has no `stream` field. The client reads the full JSON body and
returns `choices[0].message.content`.

- `data/pipelines/rag.py` `_complete` lines 147–187
- `generate_answer` lines 205–222, used by `query_node` (`services/agent/nodes.py` lines 252–258)
- `complete_turn` lines 225–229, used by casual redirects (`services/agent/harness/casual.py` lines 32–35)

The model does not emit tokens today. LangGraph `invoke` is blocking
(`services/api/app/routers/agent.py` lines 130–133). `agent_query` is a sync
FastAPI route (line 124).

Stream-mode fit:

- `messages` would fit token streaming only after the generation client itself
  streams and the graph surfaces those chunks. Today `messages` would not yield
  manager-visible tokens.
- `values` and `updates` emit node or state snapshots after a node finishes, not
  tokens.
- `custom` could carry transport events if a node wrote them; that still needs a
  streaming model client.

Node change required: yes, at least `query_node` and the casual path in
`receive_question` / `answer_casual`, plus `_complete`. If the graph still
returns the same final answer, tools, and memory writes, the change is
transport. Showing tokens before `review_output` would change what the manager
sees. When `session_id` is set, `generate_answer(..., evaluation=True)` asks for
a JSON object (`data/pipelines/rag.py` lines 190–222; `query_node` lines
257–273). Streaming those raw tokens would leak the evaluation contract unless
the transport buffers until parse.

## 3. Abort

Cancelling an asyncio generation task would not by itself stop the provider
call. `_complete` uses blocking `urllib.request.urlopen(..., timeout=60)`
(`data/pipelines/rag.py` lines 173–175). `agent_query` is sync, so FastAPI runs
it on a worker thread. There is no async model client and no cooperative cancel
check in the read loop.

A true interrupt needs a cancellable HTTP stream (or an equivalent abort of the
in-flight request) on the same worker that reads tokens. LangGraph HITL
`interrupt()` is a different mechanism and would not stop this urllib read.

## 4. Guardrails

Input, before routing (`receive_question` → `screen_question`):

- Instruction / identity / unrestricted checks: `services/agent/harness/input_guards.py`
- Topic labels personal, confidential, small talk, trivia: `services/agent/harness/content_guards.py`
- House-sauce extraction streak: `services/agent/harness/extraction.py`
- Orchestration: `services/agent/harness/screen.py` lines 22–85
- Applied in `services/agent/nodes.py` lines 69–102

Model boundary: retrieved chunks and MCP text wrapped as untrusted user data
(`services/agent/harness/external_content.py` lines 43–64; `query_node` lines
246–251).

Output, on the full answer:

- `review_output`: `services/agent/harness/output_guards.py` lines 49–60
- Applied in `_deliver` / `synthesize_answer`: `services/agent/nodes.py` lines 356–388
- Casual path also reviews output: `services/agent/harness/casual.py` lines 38–40

Streaming tokens from `query_node` before `synthesize_answer` would show text
before the output check. Input checks already run before generation.

## 5. State

History: `AgentState` does not store earlier turns. `session_id` selects the
guardrail counter; it is not a transcript (`services/agent/state.py` lines 1–8,
38).

Checkpoints: the graph compiles with in-memory `MemorySaver`
(`services/agent/graph.py` lines 93–95). Each `/agent/query` creates a new
`trace_id` and uses it as checkpoint `thread_id`
(`services/agent/tracing.py` lines 14–19; `agent.py` lines 125–132). Reconnect
cannot restore a conversation from the current checkpoint keying.

Memory writes: after a full generation, `query_node` may propose or decide
memory (`services/agent/nodes.py` lines 271–336). Guardrail counters are
process-local (`services/agent/harness/session.py` lines 1–6, 26).

If generation is cancelled midway today: the urllib call would likely still run
to completion or timeout; `query_node` would not return a partial answer;
memory writes that happen after parse would not run; `MemorySaver` would not
hold a chat transcript.

`ChatSession` does not exist in this repository. Messages are not stored.
BRIEFING fields are `session_id`, `agent_id` (`manager_support`), `user_id`,
`location_id`, `status` (`active` \| `interrupted` \| `closed`), `created_at`.
Candidate stores already in the tree: process memory (same class as
`MemorySaver` and the SSE bus), TinyDB (staff/suppliers/incidents), Postgres
(`agent_memory`, RFP). None of those currently holds chat messages.

## 6. Auth

Reuse the existing HS256 access token:

- `decode_token`: `services/api/app/security.py` lines 15–19, 90–114
- HTTP Bearer dependency: `services/api/app/deps.py` lines 15–31 (`sub` is email)
- Part 1 SSE: `authenticate_access_header` in `services/api/app/routers/events.py`
  lines 25–55; UI sends `Authorization: Bearer` via `fetch`
  (`uis/backoffice/hooks/useRfpLiveStream.ts` lines 98–106)
- Access token in the browser: `uis/backoffice/lib/session.ts` lines 6–10

`user_id`: JWT `sub` is email. TinyDB user rows have a document id
(`services/api/app/database.py` lines 276–283). `GET /auth/me` returns
`ProfileResponse` with email, name, phone, address only
(`services/api/app/models.py` lines 220–224; `auth.py` lines 80–91;
`profile_from_user` lines 286–292).

`location_id`: staff records have no location. Memory locations are restaurant
names (`services/agent/memory/locations.py` lines 10–25), not staff
`location_id`. Incident `location_id` is a ticket field
(`services/api/app/incidents.py`), not a staff assignment.

Roles: staff documents store email, password, name, phone, address
(`database.py` lines 299–307). There is no `role` field. No existing role can
authorize a supervisor to watch a session. `POST /agent/query` is
unauthenticated (`docs/architecture/agent-memory-security.md` lines 17–19).

## 7. Runtime

Local Compose and the production image start a single uvicorn process with no
`--workers`:

- `docker-compose.yml` lines 9–16
- `services/api/Dockerfile` lines 31 and 46

In-memory pub/sub is compatible with that single process. The Part 1 SSE bus is
already in-process (`services/api/app/events/bus.py` lines 1–5).

No reverse-proxy config was found in Compose. CORS allows browser origins on
ports 3000 and 3001 and `https://*.app.github.dev`
(`services/api/app/main.py` lines 113–124). `BindDbRequestMiddleware` skips
non-HTTP scopes (lines 101–104), so a WebSocket handshake would not receive the
TinyDB request id used by HTTP routes.

`uvicorn` is a declared dependency; `websockets` is present in
`services/api/uv.lock` as a uvicorn dependency. The production image copies
`services/api/app` and does not copy `services/agent`
(`docs/agent/guardrails-evaluation.md` line 54; Dockerfile production stage
lines 36–41). Compose bind-mounts `services/agent` for local development
(`docker-compose.yml` line 30).

Whether a hosted proxy would pass WebSocket `Upgrade` is UNKNOWN. Resolve by
inspecting the actual deploy front door, if one exists.

## 8. Baseline

Commands used the repo `services/api/.venv` binaries because the checkout path
contains `:`.

| Suite | Result |
| --- | --- |
| `tests/pipelines/test_guardrails_injection.py` | 29 passed |
| `tests/pipelines/test_agent_memory*.py` | 71 passed |
| `tests/pipelines/test_rfp_*.py` | 207 passed |
| Agent routing / evals / MCP / external-tool evals, first run after company-tools venv install | 27 passed, 1 skipped, 5 MCP setup errors (`MCP server did not become healthy`, empty captured logs) |
| Isolated `test_mcp_connection_discovers_tools` | 1 passed in 59.11s |
| `tests/pipelines/test_agent_mcp.py` rerun | 6 passed in 73.67s |
| Full `services/api` pytest, `RFP_INTAKE_TEST_DATABASE_URL` unset | 1 failed, 181 passed, 29 skipped, 1126.38s. Failure: `tests/test_staff_lock.py::test_overlapping_login_me_and_streams_do_not_freeze_health` (`httpx.ReadTimeout`). Test timeouts include health 2.0s and pool 8s (lines 285–343). |
| Isolated staff-lock rerun | 1 passed in 53.57s |
| CI RFP API suite matching `.github/workflows/rfp-intake.yml` lines 58–65, first local attempt overlapping other load | failures including a 1.0s timing assert |
| Same CI RFP API suite, later isolated run | 37 passed, 2 deselected, 484.42s |
| `uis/backoffice` `npm run test:rfp-display` | 46 passed |
| `uis/backoffice` `./node_modules/.bin/tsc --noEmit` | exit 0 |

Generation credentials: `.env`, `.env/local`, and `services/api/.env` are
absent. After `rag._load_env()`, `GENERATION_API_KEY`, `EMBEDDING_API_KEY`,
`GENERATION_MODEL`, `EMBEDDING_MODEL`, `GENERATION_BASE_URL`, and
`EMBEDDING_BASE_URL` were unset. Live generation probe: skipped. Whether the
agent’s generation credentials work: UNKNOWN. Resolve by placing the keys in a
gitignored env file and retrying a generation call without printing secrets.
The live grounded eval skip is not a pass (`tests/pipelines/test_agent_evals.py`
lines 45–58). Part 1 progress recorded a prior generation HTTP 401; that
observation was not re-run here.

## Conflicts

- BRIEFING requires JWT plus `user_id` and `location_id`. Current
  `/agent/query` is unauthenticated. Staff records have no location or role.
- Assignment wants tokens as generated. Current generation is non-streaming,
  and output guards run on the full answer.
- Backoffice manuals UI is `/knowledge/query`, not `manager_support`.
- Production Docker image omits `services/agent`.
- `docs/architecture/agent-memory-architecture.md` line 3 still says memory is
  not on `main`; later merges put it on `main`.
- `memory-bank/projectbrief.md` names Felipe Guerrero and supervisors.
  Root `CONTEXT.md` on `main` is the Milestone 1 website briefing and does not
  name those roles. Staff auth still has no role field.
- `.project_instructions/README (8).md` says BRIEFING field names are
  indicative and points at `content/contexts/real-time-communication/`. The
  Phase 0 instruction and the Part 2 BRIEFING say BRIEFING names govern, and
  work stays in `services/`, `uis/`, and `tests/`.

## Risks

- Token streaming without a cancellable provider read cannot meet a true
  interrupt.
- Streaming before `review_output` can show blocked content.
- Evaluation JSON must not be streamed as chat tokens.
- Current checkpoint `thread_id` is a per-request `trace_id`, so reconnect
  cannot rehydrate from LangGraph state as keyed today.
- In-memory session state dies with the process.
- Staff-lock and MCP health checks are timing-sensitive on this machine; CI on
  `11edd09` was green.
- Production deploy of the agent path needs `services/agent` in the image.

## UNKNOWN

- Live generation and embedding credentials: no local env files; probe skipped.
- Hosted WebSocket proxy / Upgrade behavior: no proxy config in this repo.
- Whether MCP setup errors on the first post-install run were cold-start versus
  the 45s health wait in `tests/pipelines/mcp_stack.py` lines 190–202.

## Decisions needed before later phases

1. Chat UI location. Options: new authenticated backoffice page; extend
   `/knowledge`. Recommendation: new authenticated page in `uis/backoffice`.
2. Auth scope. Options: WebSocket only; also protect `POST /agent/query`.
   Recommendation: require the existing JWT on the WebSocket; leave
   `/agent/query` unchanged unless a later task asks to protect it.
3. `user_id` value. Options: JWT email (`sub`); TinyDB document id.
   Recommendation: email, because that is what the current token carries.
4. `location_id` source. Options: manager selects a restaurant when opening the
   session; add location to staff records. Recommendation: session field chosen
   at start, using an existing restaurant identifier the user confirms. Do not
   invent a staff-location schema in this milestone without confirmation.
5. Supervisor watch. Options: session owner only; add a role model.
   Recommendation: owner-only until a role exists. Optional supervisor tabs in
   the reference README cannot be authorized from current staff records.
6. Output-guard timing. Options: stream tokens then replace on failed review;
   buffer until `review_output`. Recommendation: keep `review_output` on the
   delivered text; do not show unchecked model text. Confirm if live tokens
   must appear before that check.
7. ChatSession persistence. Options: process memory; Postgres.
   Recommendation: process memory plus an in-process message list for
   reconnect, matching single-process Compose, unless restart restore is
   required.
8. Evaluation JSON. Options: keep `evaluation=True` when `session_id` is set
   and stream only the parsed answer after the full model body; drop
   evaluation on the chat path. Recommendation: keep current memory evaluation
   behavior and do not stream the raw JSON.
