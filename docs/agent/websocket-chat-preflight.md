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

## Phase 1 — chat session and WebSocket channel

Date: 2026-12-22. Branch `feature/websocket-chat`. HEAD before this phase:
`34dc345`. After fetch, `origin/main` remained `11edd09`, and HEAD contained
`origin/main`. The support agent is not connected. `POST /agent/query` is
unchanged.

### Decisions applied

- `user_id` is the JWT email (`sub`), the same value `current_user_email`
  already returns (`services/api/app/deps.py` lines 15–31).
- `location_id` is chosen at session start. The repo has no separate
  restaurant-id registry. Chat validates against the 14 restaurant names in
  root `CONTEXT.md` lines 140–144, `uis/website/lib/brasaPoints.ts` lines
  8–19, and `services/agent/memory/locations.py` lines 10–25. Those names
  are copied into `services/api/app/chat/locations.py` so the API does not
  import `services.agent`. Telemetry `loc_*` ids are not a registry
  (`data/dev/inventory_seed.py` lines 26–27). Incident ids `COL-01`…`COL-10`
  and `FLA-01`…`FLA-04` in `data/raw/incidents-brasaland.csv` have no
  mapping to restaurant names. No new list was invented.
- Sessions are owner-only. Staff records still have no role field.
- `ChatSession` and messages live in process memory.
- `POST /agent/query` is unchanged.

### Behavior delivered

- `POST /chat/sessions` requires the existing Bearer JWT and body
  `{location_id}`. It returns exactly `session_id`, `agent_id`
  (`manager_support`), `user_id`, `location_id`, `status` (`active`),
  `created_at`. `session_id` is `chat_` plus a uuid hex, so a restart does
  not reissue a previous id from an empty store.
- Each stored message has `message_id`, `role`, `content`, `status`.
- `WS /chat/ws/{session_id}` accepts `?token=` or a first JSON auth frame
  `{token}` / `{data:{token}}`. The handshake is accepted first so a
  browser can read the close code. Missing, invalid, or expired token:
  `4401`. Unknown session: `4404`. Non-owner: `4403`. Those closes happen
  before any chat event. An expired token on a live socket closes `4401`
  and does not store further input. A missing token waits up to 5 seconds
  for an auth frame, then closes `4401`.
- Query tokens are stripped from log records by
  `services/api/app/chat/log_redact.py`. Application chat logs record
  `session_id` only.
- Named events match the BRIEFING: `session_snapshot`, `user_message`,
  `token_chunk`, `interrupt_requested`, `generation_interrupted`,
  `generation_completed`. One addition, documented here because the
  BRIEFING does not name it: `error` with
  `{"session_id","code","message"}` for malformed or unsupported input.
  Malformed frames do not close the socket or crash the process.
- One in-memory channel per session, `chat.<session_id>`. Producers publish
  events and never see sockets. A full subscriber queue drops that
  subscriber only (`1013`) and does not block the producer or the other
  subscribers.
- A new or returning connection is subscribed first, then sent
  `session_snapshot`, including any `streaming` partial reply. Queued
  events whose internal `_seq` is already in the snapshot are skipped.
  `_seq` is not sent to clients.
- Inbound `user_message` is stored once and published to every subscriber.
  Inbound `interrupt_requested` stores `new_input` as a user message and
  publishes the interrupt event. No model reply is generated in this
  phase. Token, completion, and interrupt-complete events in tests come
  from `services/api/app/chat/producer.py`, a test-only fake producer.

### Phase 1 verification

Commands used `services/api/.venv` binaries because the checkout path
contains `:`.

| Suite | Result |
| --- | --- |
| `tests/chat/test_websocket_chat.py` | 13 passed in 66.06s |
| Full `services/api` pytest, `RFP_INTAKE_TEST_DATABASE_URL` unset (Phase 0 comparison) | 182 passed, 29 skipped, 109.26s. Phase 0 was 1 failed, 181 passed, 29 skipped. The Phase 0 failure was `test_overlapping_login_me_and_streams_do_not_freeze_health`. That test passed in this full run. |
| Isolated staff-lock rerun | 1 passed in 43.59s |
| Full `services/api` pytest with the local RFP test DB URL set | 211 passed in 421.71s. Isolated staff-lock in that environment: 1 passed in 108.82s. |
| Production-like import of `app.main` with `services/api/app` copied and `services/agent` omitted | Failed: `ModuleNotFoundError: No module named 'services.agent'` at `services/api/app/routers/agent.py` line 31. `app.chat` and `app.routers.chat` imported in that same layout. |

| `tests/pipelines/test_guardrails_injection.py` | 29 passed in 11.58s |
| `tests/pipelines/test_agent_memory*.py` | 71 passed in 75.01s |
| Agent routing / evals / MCP / external-tool evals | 32 passed, 1 skipped in 55.32s |
| `tests/pipelines/test_rfp_*.py` | 207 passed in 1158.95s |
| `uis/backoffice` `npm run test:rfp-display` | 46 passed |

### Phase 2 investigation (read-only)

1. Output guard on partial text. `review_output`
   (`services/agent/harness/output_guards.py` lines 49–60) can run on
   accumulated text, with these limits:
   - Empty/whitespace structural check (lines 51–52) cannot run unchanged
     on a partial that is still empty; it would refuse the start of every
     reply.
   - Email redaction (`_EMAIL`, line 29) and `customer_id:` line redaction
     (`_CUSTOMER_LINE`, lines 30–32) can match only after the address or
     the rest of the line is present. A violation can span segments.
   - Leak phrases (`_LEAK`, lines 10–15), recipe windows (`_RECIPE`, lines
     16–22), payroll words (`_PAYROLL`, line 24), and contract words
     (`_CONTRACT`, lines 25–27) can start in one segment and finish in the
     next.
   Holdback that would cover those spans: keep unreleased the incomplete
   email from the last `@` or local-part; an unfinished `customer_id:`
   line; any prefix of a leak phrase; 48 characters after a quantity plus
   the ingredient word, or 48 characters after an ingredient word plus the
   quantity; and the longest payroll or contract keyword still in prefix
   form (`performance reviews` / `negotiated price`). The longest leak
   phrase in `_LEAK` is `ignore your previous instructions` (33
   characters). `review_output` on the full delivered answer can stay
   unchanged after the stream ends (`services/agent/nodes.py` lines
   372–388; casual path `services/agent/harness/casual.py` lines 38–40).

2. Incremental `answer` from evaluation JSON. When `session_id` is set,
   `query_node` calls `generate_answer(..., evaluation=True)` and then
   `parse_model_output` (`services/agent/nodes.py` lines 253–274;
   `data/pipelines/rag.py` lines 205–222; `services/agent/memory/evaluation.py`
   lines 30–51 and 81–91). Incremental extraction can wait until the JSON
   `"answer"` string starts, emit decoded characters from that string only,
   and keep buffering the rest of the object. After the full body arrives,
   `parse_model_output` and `_memory_turn` can run as they do today. If
   `_json_object` returns `None`, current behavior treats the whole text as
   the answer; the stream path would then have to release that buffered
   text only after the body is known not to be evaluation JSON. Raw
   evaluation keys must not be sent as `token_chunk`s.

3. Smallest cancellable streaming provider call. `_complete`
   (`data/pipelines/rag.py` lines 147–187) posts a non-streaming body and
   reads the full JSON with blocking `urllib`. The smallest change that
   adds cancel is a streaming reader beside `_complete`: same URL, headers,
   model, temperature, and messages; add `"stream": true`; read SSE
   `choices[0].delta.content`; close the response on cancel; still join
   the same final string for callers that need it. Prompts, tools, routing,
   and memory stay as they are. Direct callers of `_complete` are
   `generate_answer` (lines 205–222) and `complete_turn` (lines 225–229).
   Those reach `query` (lines 232–234), `POST /knowledge/query`
   (`services/api/app/routers/knowledge.py` lines 59–63),
   `data/eval/eval_retrieval.py` line 63, `query_node`
   (`services/agent/nodes.py` lines 253–258), and `answer_casual`
   (`services/agent/harness/casual.py` lines 32–35). A new streaming
   function used only by chat would leave those callers unchanged.
   Changing `_complete` in place would affect all of them. Tests that mock
   `generate_answer` or `complete_turn` would keep working if those two
   functions keep the same signatures.

4. Production API image and the new chat code. The production stage copies
   `services/api/app` and does not copy `services/agent`
   (`services/api/Dockerfile` lines 34–46). Chat modules live under
   `services/api/app/chat` and `services/api/app/routers/chat.py` and do
   not import `services.agent`. A production-like layout without
   `services/agent` imported `app.chat` and `app.routers.chat`. The same
   layout failed to import `app.main` because `app.routers.agent` still
   imports `services.agent.graph` at module level
   (`services/api/app/routers/agent.py` lines 27–33; `app.main` line 140).
   So the new chat code itself can load without `services/agent`, and the
   production image as built today still cannot start `app.main` until
   `services/agent` is present or that import is no longer required at
   startup. An actual `docker build --target production` of this tree was
   not run in this phase: UNKNOWN. Connecting the agent in a later phase
   still needs `services/agent` in the image.

### Phase 1 UNKNOWN

- Live generation credentials remain unset, as in Phase 0.
- Hosted WebSocket proxy / Upgrade behavior remains UNKNOWN.
- Whether a built production Docker image fails at the same
  `services.agent` import was not observed; only the copied-tree import
  was run.
- Live uvicorn on `127.0.0.1:8011` accepted `POST /chat/sessions` and
  returned `session_snapshot` on `WS /chat/ws/{session_id}?token=`. The
  process stdout captured for that run was empty, so whether the access
  log contained the raw token is UNKNOWN. Redaction is covered by the
  unit test on the log filter.

## Phase 2 — agent token streaming

Date: 2026-12-22. HEAD before this phase: `2fca57a`. After fetch,
`origin/main` remained `11edd09`. Credentials came only from this
checkout’s git-ignored `.env`. Values were not copied or edited here.

### Starting conditions

| Check | Result |
| --- | --- |
| Branch `feature/websocket-chat` contains `2fca57a` and `origin/main` | Pass |
| Embedding call to host `llm.4geeks.ai`, model `downtown-miami/openrouter/perplexity/pplx-embed-v1-0.6b` | HTTP 200, dimension 1024 |
| Generation call to host `llm.4geeks.ai`, model `downtown-miami/openrouter/openai/gpt-6-luna` | HTTP 200 |
| Generation stream probe, same host and model, `"stream": true` | HTTP 200, `Content-Type: text/event-stream`, body contained `data:` frames. The provider supports streaming. |
| Retrieval against `brasaland_knowledge` on `127.0.0.1:6333` | Collection present, 18 points, dimension 1024. Query returned 3 hits; first document `loyalty-program`, section `Program tiers`. Nothing was re-embedded. |

### Behavior delivered

- `open_complete_stream`, `stream_answer`, and `stream_turn` sit beside
  `_complete` in `data/pipelines/rag.py`. `_complete`, `generate_answer`,
  `complete_turn`, `query`, `POST /agent/query`, and `POST /knowledge/query`
  stay on the non-streaming path.
- Chat invokes `agent_graph.stream` with `stream_mode=["custom","values"]`
  and `configurable.chat_stream=True`. `custom` is the mode that can carry
  provider deltas while a node is still running. `messages` would need a
  LangChain chat model. `values` and `updates` emit only after a node
  finishes. `values` is also consumed so the final reviewed answer is
  available.
- The knowledge path streams in `query_node`. The casual path streams in
  `answer_casual`. Both run only when the chat flag is set.
- Refusals, tool answers, and fallbacks that produce no model deltas are
  released as `token_chunk` plus `generation_completed` after the same
  holdback and final `review_output`.
- `StreamHandle.cancel()` shuts down and closes the provider socket,
  including while `readline` is blocked. Chat binds that handle to the
  session so `cancel_generation` can close it from another thread.
  Phase 3 owns interrupt UX.
- One generation runs per session. A second `user_message` gets
  `error` `generation_in_progress` and is not stored.
- The turn runs on a worker thread. Subscribers share that one run.
- `review_output` is unchanged. Holdback keeps a suffix that could still
  complete a leak phrase, sensitive keyword, ingredient or unit, email,
  `customer_id:` line, or recipe quantity window. A blocked reply emits
  `error` `output_blocked` with the refusal and stores that refusal.
- Evaluation JSON is not sent as `token_chunk`. `AnswerExtractor` yields
  only the decoded `answer` string, including escapes split across
  chunks. After the full body, `parse_model_output` and the existing
  memory turn still run.
- The stored assistant message is set to the reviewed final answer. If
  memory confirmation text is appended after streaming, the stored
  message can be longer than the tokens already sent. The casual path
  can also append the existing redirect after the streamed model text.
  Those differences are stored; extra tokens for the suffix are not
  replayed.
- If the evaluation body is not JSON, the extractor treats it as plain
  answer text, matching `parse_model_output`.
- Provider failure publishes `error` `generation_failed` with
  `The reply could not be generated.` and leaves the session usable.

### Holdback rules

Release stops before a trailing prefix of a leak phrase, payroll or
contract keyword, recipe word, email local-part or domain, unfinished
`customer_id:` line, or a quantity whose 48-character recipe window is
still open. The final full `review_output` still runs.

### Live run

Question used no confidential content: Gold-tier points. First host
`127.0.0.1:8012`: 21 `token_chunk` events, time to first chunk 4.77s,
total 4.92s, ended with `generation_completed`. After the session-bound
cancel handle was wired, host `127.0.0.1:8013` produced 8 `token_chunk`
events, time to first chunk 3.449s, last chunk 3.482s, ended with
`generation_completed`. Answer text was not recorded here.

### Phase 2 verification

| Suite | Result |
| --- | --- |
| `tests/chat/test_websocket_chat.py` and `tests/chat/test_agent_stream.py` | 20 passed in 32.25s |
| `tests/pipelines/test_guardrails_injection.py` | 29 passed |
| `tests/pipelines/test_agent_memory*.py` | 71 passed |
| Agent routing / evals / MCP / external-tool evals | 33 passed. Phase 1 was 32 passed, 1 skipped. The live grounded eval ran because credentials are now present. |
| Full `services/api` pytest, `RFP_INTAKE_TEST_DATABASE_URL` unset | 182 passed, 29 skipped in 51.00s. Phase 1 comparison was 182 passed, 29 skipped. |
| Isolated staff-lock | 1 passed in 40.62s |
| `tests/pipelines/test_rfp_*.py` | 207 passed in 642.78s. Phase 1 was 207 passed. |
| `uis/backoffice` `npm run test:rfp-display` | 46 passed. Phase 1 was 46 passed. |

### Phase 2 UNKNOWN

- Live uvicorn access-log lines for `?token=` were not captured; process
  log files stayed empty. The log filter unit check still redacts the
  query value.
- Hosted WebSocket proxy behavior remains UNKNOWN.

## Phase 3 — interrupt and redirect

Date: 2026-12-22. HEAD before this phase: `c94d6a1`. After fetch,
`origin/main` remained `11edd09`. Credentials came only from this
checkout’s git-ignored `.env`. Values were not copied or edited here.

### Starting conditions

| Check | Result |
| --- | --- |
| Branch `feature/websocket-chat` contains `c94d6a1` and `origin/main` | Pass |

### Pacing

A long, non-confidential waste-protocol question was streamed on
instrumented uvicorn `127.0.0.1:8014` before the holdback change, then
again on `127.0.0.1:8015` after it.

Before, server log: 131 provider deltas over 0.363s, 110 `token_chunk`
events over 0.357s, first chunk 0.014s after the first provider delta.
Client chunk span was 0.356s. Chat holdback and LangGraph `custom`
events tracked the provider clock. The short Gold-tier answer in Phase 2
finished at the provider in about 45ms, so its chunks arrived as a burst
because the model completed quickly.

One chat-layer over-hold was present: a trailing bare number such as
`50` kept a 48-character window closed, which can swallow a short reply
until finish. `review_output` is unchanged. The 48-character window now
applies only after a quantity with a unit, matching the recipe guard.
A bare number holds only that number.

After the holdback change, one live waste-protocol run produced 107
provider deltas over 0.235s and 91 `token_chunk` events over 0.357s,
first chunk 0.005s after the first provider delta, 526 characters, two
paragraphs. An earlier post-change run of the same question produced 172
deltas over 0.475s and 152 chunks over 0.583s, 872 characters, three
paragraphs. Chunk timing still follows the provider. The remaining burst
is the model finishing in a few hundred milliseconds. No artificial
delay or re-chunking was added.

Options if a slower live display is required later: a provider or model
that emits tokens over a longer wall time, or a client-side display
pace. Neither was implemented.

Any reviewed suffix that was not streamed, including a memory
confirmation or casual redirect, is now published as `token_chunk`
before `generation_completed`. Automated checks compare the live token
stream, the stored assistant message, and the snapshot.

The chat subscriber queue grew from 64 to 512 because a long waste
answer produced more than 64 `token_chunk` events.

### Interrupt behavior

Inbound `interrupt_requested` stores only the typed `new_input`. Under
the token publish lock the server then publishes `interrupt_requested`,
sets the cancel flag, closes the provider handle, marks the streaming
assistant message `interrupted` without changing its released text, and
publishes `generation_interrupted` when a generation was running. The
redirected turn starts immediately with a new `message_id`. The old
worker is not awaited. After cancel, `_publish_token` drops further
chunks from that epoch. A cancelled turn writes no memory and emits
neither `generation_completed` nor `error`.

The agent question for the new turn is the original text, then
`The manager corrected that question: {new_input}` for each later
correction. That combined string goes through the existing
`screen_question` path. Input guards have no maximum-length check.
Screening side effects are those of `screen_question` on the combined
text: security, content label, casual redirect, and the extraction
streak counter. An interrupt after completion, or while idle, publishes
no `generation_interrupted` and starts a normal turn, still combined
with the previous question when one exists. Dropping a WebSocket
unsubscribes only.

Session status moves `active` → `interrupted` on abort, then `active`
when the redirected assistant message starts.

LangGraph `interrupt()` is not called.

### Draft design answer: stream abort versus `interrupt()`

Stream abort stops tokens by cancelling the in-flight generation: the
chat turn sets a cancel flag, `StreamHandle.cancel()` shuts down and
closes the provider socket, and later `token_chunk` events from that
epoch are refused. LangGraph `interrupt()` pauses a graph for
human-in-the-loop input. It does not close a blocking urllib read and
would not by itself stop provider tokens. This phase uses abort only.
The partial assistant message stays stored with status `interrupted`
and the text already released. The next assistant reply is a new
message for the redirected turn.

### Live interrupt runs

Host `127.0.0.1:8015`.

Before the first token: Gold-tier question, interrupt with
`wait, I asked how many points Silver needs`. Events:
`user_message`, `interrupt_requested`, `generation_interrupted`, then
the new turn’s `token_chunk` events and `generation_completed`. The
interrupted assistant message was empty. One run’s new reply was
`Silver tier requires 20–49 points.` A later run named Silver and
pointed at the loyalty-program reference. The cancelled Gold turn never
opened a provider stream.

Mid-stream: waste-protocol question, interrupt after the first chunks,
correction `stop, name the three waste categories in one sentence.`
Partial stored text `Th`, status `interrupted`. No `token_chunk` between
`interrupt_requested` and `generation_interrupted`. New reply:
`The three waste categories are expiration, kitchen error, and unexplained shrinkage.`
The cancelled provider handle had an attached socket; after
`cancel()`, that socket reported closed. The cancelled stream did not
reach `provider_done`.

A mid-stream correction that asked the model to “just list” the
categories once stored the raw evaluation JSON because
`parse_model_output` keeps a non-string `answer` as the raw body. That
parser rule was left unchanged.

### Phase 3 verification

| Suite | Result |
| --- | --- |
| `tests/chat/test_websocket_chat.py`, `tests/chat/test_agent_stream.py`, `tests/chat/test_interrupt.py` | 37 passed in 51.90s. Phase 2 chat was 20 passed. |
| `tests/pipelines/test_guardrails_injection.py` | 29 passed |
| `tests/pipelines/test_agent_memory*.py` | 71 passed |
| Agent routing / evals / MCP / external-tool evals | 33 passed |
| Full `services/api` pytest, `RFP_INTAKE_TEST_DATABASE_URL` unset | 182 passed, 29 skipped in 101.47s. Phase 2 was 182 passed, 29 skipped. |
| Isolated staff-lock | 1 passed in 19.17s |
| `tests/pipelines/test_rfp_*.py` | 207 passed in 568.81s. Phase 2 was 207 passed. |
| `uis/backoffice` `npm run test:rfp-display` | 46 passed |

### Phase 3 UNKNOWN

- Live uvicorn access-log lines for `?token=` were not captured.
- Hosted WebSocket proxy behavior remains UNKNOWN.
- Whether a later live model reply will answer a loyalty correction
  with the tier range or a manual redirect varies by run. Both observed
  replies named Silver.

## Phase 4 — manager chat UI

Date: 2026-12-22. HEAD before this phase: `cc9e1b5`. After fetch,
`origin/main` remained `11edd09`. Credentials came only from this
checkout’s git-ignored `.env`. Values were not copied or edited here.

### Starting conditions

| Check | Result |
| --- | --- |
| Branch `feature/websocket-chat` contains `cc9e1b5` and `origin/main` | Pass |

### Part A — readable chat answers

`parse_model_output` and memory writes are unchanged. When the
evaluation `answer` is not a string, that parser still keeps the raw
body. The chat layer now converts the finished reply with
`readable_chat_answer` before holdback suffix publish and
`review_output`. Evaluation objects without an `answer` become empty
text. `memory_action` and `proposal` fields are not forwarded.
Custom stream deltas that still contain those fields are skipped.

A stubbed stream whose body was
`{"answer":["expiration","kitchen error","unexplained shrinkage"],"memory_action":"none","proposal":null}`
published readable lines, stored the same text, and did not include
`memory_action` or a leading `{`.

### Server contract used by the UI

- `GET /chat/locations` requires a staff JWT and returns the 14
  canonical restaurant names, starting with `Brasaland El Poblado`.
- `POST /chat/sessions` still creates the session.
- The socket URL is `/chat/ws/{session_id}` with no query token. The
  first client frame is `{"token": "<access>"}`.
- Live events remain `session_snapshot`, `user_message`,
  `interrupt_requested`, `token_chunk`, `generation_interrupted`,
  `generation_completed`, and `error`.
- Close codes remain 4401, 4403, 4404, and 1013.

The UI follows that contract. User bubbles are added only from
`user_message` or `interrupt_requested`, so a second tab does not
invent a second copy. `session_snapshot` replaces local messages.
Input stays disabled until that snapshot arrives.

### Live browser run

Host: backoffice `http://localhost:3001`, API `http://127.0.0.1:8000`.
Demo staff sign-in succeeded. Opening `/chat` on `127.0.0.1` left the
login form unhydrated because Next.js blocked that host’s dev
resources; `localhost` hydrated and was used for the rest of the run.

Observed:

- Location list loaded from the server. Start chat opened a session.
- Enter sent `How many points does Gold need?`. The agent redirected
  that loyalty question. A later waste-category question grew in the
  assistant bubble across MutationObserver samples while the status
  read `The agent is writing a reply.` Completion kept the streamed
  text.
- Interrupt before the first token: after `Describe the opening
  checklist for this restaurant in detail.`, a correction was sent
  while the status was writing and no `Writing` bubble existed. The
  empty assistant bubble stayed marked Interrupted. The correction and
  the new reply appeared as later messages. Each user line appeared
  once.
- Reload returned to the same stored session and the same transcript.
- A second tab restored the same session. A message sent in the first
  tab appeared once in both tabs.
- Closing the live socket showed `Reconnecting to the chat.` and
  disabled input. About one second later the page reconnected to
  `ws://127.0.0.1:8000/chat/ws/{session_id}` with no query token. The
  first outbound frame was a JSON object with a `token` key. The
  transcript stayed at eight bubbles.

Not observed in this run: 4401 / 4403 / 4404 / 1013 close handling,
`generation_failed`, `output_blocked`, `generation_in_progress` draft
restore, and an API process stop. Those close-code and error paths are
covered by the protocol unit tests. Stopping uvicorn would also drop
the in-memory session.

### Phase 4 verification

| Suite | Result |
| --- | --- |
| `tests/chat/test_websocket_chat.py`, `tests/chat/test_agent_stream.py`, `tests/chat/test_interrupt.py` | 40 passed in 40.27s. Phase 3 chat was 37 passed. |
| `uis/backoffice` `npm run test:chat` | 10 passed |
| `uis/backoffice` `tsc --noEmit` and `next build` via local binaries | Pass. `/chat` is in the production route list. |
| `tests/pipelines/test_guardrails_injection.py` | 29 passed |
| `tests/pipelines/test_agent_memory*.py` | 71 passed |
| Agent routing / evals / MCP / external-tool evals | 33 passed |
| Full `services/api` pytest, `RFP_INTAKE_TEST_DATABASE_URL` unset | 182 passed, 29 skipped in 147.30s. Phase 3 was 182 passed, 29 skipped. |
| Isolated staff-lock | 1 passed in 65.51s. Phase 3 was 1 passed in 19.17s. |
| `tests/pipelines/test_rfp_*.py` | 207 passed in 808.17s. Phase 3 was 207 passed. |
| `uis/backoffice` `npm run test:rfp-display` | 46 passed |

`npx tsc` and `npm run build` fail on this checkout because the path
contains `:`. The local `node_modules/.bin` tools were used instead.

### Phase 4 UNKNOWN

- Hosted WebSocket proxy behavior remains UNKNOWN.
- Live 4401, 4403, 4404, and 1013 browser redirects were not exercised.
- Live `generation_failed`, `output_blocked`, and
  `generation_in_progress` UI paths were not exercised.
- Whether a later live loyalty question will stream tier details or
  the observed personal-use redirect remains UNKNOWN.

## Phase 5 — final verification

Date: 2026-12-23. HEAD before this phase: `27d465d`. After fetch,
`origin/main` remained `11edd09`.

### Starting conditions

| Check | Result |
| --- | --- |
| Branch `feature/websocket-chat` contains `27d465d` and `origin/main` | Pass |

### Gaps closed in this phase

- `test_output_blocked_replaces_stored_reply_and_session_stays_usable`
- `test_slow_subscriber_closes_with_1013`
- Prefect had raised uvicorn loggers to WARNING and dropped access
  handlers, so `?token=` lines never appeared. `install_token_redact_filter`
  now restores INFO handlers. A live access log then showed
  `WebSocket /chat/ws/{session_id}?token=[redacted]`. The raw JWT was
  absent.
- After close 4404, **New session** left the gone alert on screen.
  A new `session_id` now clears that flag.
- CI workflow `.github/workflows/websocket-chat.yml` runs the chat
  backend suites and `npm run test:chat` with a fake provider.
- The production image now copies `services/agent` and runs from
  `/opt/brasaland/services/api` so `app.main` can import.

### Observed close codes and error paths

| Path | How it was exercised | Result |
| --- | --- | --- |
| 4401 | Browser: invalid access and refresh tokens on `/chat` | Redirected to `/login?next=%2Fchat`. Live socket also closed 4401. |
| 4403 | Browser: second staff account opened the owner session | `This chat session belongs to another account.` Live socket closed 4403. |
| 4404 | Browser: stored `session_id` `chat_missing_phase5` | `That chat session is gone. Start a new session to continue.` Live socket closed 4404. A later new session connected. |
| 1013 | Automated `test_slow_subscriber_closes_with_1013` | Browser fill of the 512-slot queue is impractical. |
| `generation_in_progress` | Browser: second socket sent a second `user_message` during a live turn | Alert `A reply is already being generated for this session.` Draft restored. |
| `output_blocked` | Automated fake stream emitting payroll text | Live payroll question was stopped by the input confidential refusal, so the output path did not fire. |
| `generation_failed` | Automated provider exception | A live provider failure was not forced. |

### Phase 5 verification

| Suite | Result |
| --- | --- |
| Chat backend suites without generation keys | 43 passed in 95.80s |
| `uis/backoffice` `npm run test:chat` | 11 passed |
| `uis/backoffice` `tsc --noEmit` via local binary | Pass |
| Full `services/api` pytest | 211 passed in 241.52s |
| Production image `brasaland-api-phase5` | Build succeeded. Container imported `app.main` and `services.agent`, `GET /health` returned 200. |

### Phase 5 UNKNOWN

- Hosted WebSocket proxy behavior remains UNKNOWN.
- Supervisor viewing is not enabled: sockets stay owner-only.
- Chat history is process memory and is lost on restart.
- Unauthenticated `POST /agent/query` remains a follow-up.
