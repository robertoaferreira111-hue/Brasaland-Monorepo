# Operational memory foundation

Implemented on `feature/agent-memory` at `3ee33144e6616beb136b4006890292cbdf4ec050`. Not merged to `main`.

## Storage

Schema `agent_memory` in `services/api/supabase/migrations/20261203230000_create_agent_memory.sql`.

Tables: `proposals`, `decisions`, `memories`, `audit_events`, `consolidations`.

An active fact is unique on `(location_key, category, subject_key)` while `status = 'active'`. One pending proposal per `session_id` is reserved by a partial unique index. This foundation's `create`, `update`, and `supersede` write an already-approved proposal, so they do not occupy that pending slot.

`location_key` is constrained to the 14 restaurants in root `CONTEXT.md`. Categories are `hours`, `suppliers`, `known_incidents`, `procedure_exceptions`, and `communication_preferences`. Hours and suppliers get `review_due_at` 90 days ahead. That mark is not expiry.

Approval writes `verification_status = unverified`. A cited incident id may be stored in `verification_ref` and does not change that status. `transition_verification` is a separate server call:

| From | To | Server check |
| --- | --- | --- |
| `unverified` | `source_supported` | One of the four company manuals contains the stored fact. The recorded reference is `manual:<document>`. |
| `source_supported` | `verified` | The caller names `authoritative_manual_reconfirmation`. The server reads that cited manual again and the fact is still present. `verification_process` and `verification_updated_at` are stored. |

`unverified` cannot jump to `verified`. A changed fact is superseded as a new `unverified` row. The check reads `docs/company-knowledge-base/` and does not write `brasaland_knowledge`.

The migration does not write `brasaland_knowledge`. The agent does not apply the file. No shared database was migrated.

## Interface

`MemoryStore` in `services/agent/memory/store.py`, exported from `services.agent`.

| Method | Effect |
| --- | --- |
| `create` | Stores one approved fact, or returns `duplicate_noop` when the same text is already active. Different text for the same subject raises `DuplicateActiveMemory`. |
| `get` | Reads one row, including superseded and expired history. |
| `retrieve` | Active, unexpired rows for one restaurant. Optional category and subject filters. No semantic search. |
| `update` | Same path as `supersede`. |
| `supersede` | Marks the previous row superseded and inserts the next version. The previous row must already be inactive before the new active insert, because the unique index checks each statement. |
| `expire` | Marks one active row expired. The status change and the audit row are one commit. |
| `transition_verification` | Applies one allowed verification step above. Not called by `create` or by the graph. |

`actor_id` stays null and `actor_type` is `unauthenticated_session`. Refused payroll, customer contact details, and unresolved locations are audited by reason code. The refused text is not stored. A duplicate of the same active fact returns `duplicate_noop` and writes no audit event.

A memory change and its audit event are staged together. The repository assigns both only after every statement succeeds. A failed audit leaves the previous rows in place. Proposal and decision rows are still written for an approved create or supersede.

`query_node` loads answer context through `services.agent.memory.context.load_answer_memory_context` before the existing `generate_answer` call. Active facts for one resolved restaurant and the session-owned pending proposal are appended as untrusted retrieved chunks. The graph still does not call `transition_verification`. A model reply cannot create a memory; conversational activation still requires `DecisionStore` approval. `MemoryStore.create` remains a server-side authorized write used by tests and explicit callers, not by `query_node`.

No dependency was added. The repository uses the existing `psycopg` and `python-dotenv` packages.

## Tests

`services/api/.venv/bin/pytest tests/pipelines/test_agent_memory.py tests/pipelines/test_agent_memory_postgres.py -q --tb=short`

22 passed, 6 skipped.

The 22 passing tests use the in-memory repository, plus one control-flow check that a failed audit statement calls `rollback` and does not call `commit`. That check does not open Postgres. Covered behavior includes create, retrieve, update, supersede, expire, location isolation, category filtering, duplicate no-op, invalid records, prohibited content, verification transitions, and a failed audit leaving the previous fact in place.

The 6 skipped tests are `tests/pipelines/test_agent_memory_postgres.py`. Each skip reason is `AGENT_MEMORY_TEST_DATABASE_URL is not set. In-memory tests are not Postgres evidence.` Docker was not running, and no local Postgres server was available. Those tests refuse a database named `brasaland`. They were not run, so they are not database evidence.

## Pending proposals and decisions

`services/agent/memory/proposals.py` validates a model candidate and inserts one `pending` row. The row expires after 7 days. A second candidate in that session is not inserted while a pending row exists. Every proposal is `unverified`.

`services/agent/memory/decisions.py` applies `approve`, `reject`, `edit`, `ambiguous`, and `discard` to the pending row owned by the current `session_id`. Model-supplied proposal ids do not override that ownership. Bare `yes` or `sí` is not approval. Approve is the only path that writes an active memory, and it keeps `verification_status = unverified`. Reject, edit, ambiguous, and discard do not create active memory. Edit marks the old proposal `edited` and inserts a new pending row with a new id.

`POST /agent/query` still returns `answer` and `trace_id`. Optional `memory_proposal` reflects the current pending proposal and is omitted when there is none.

`services/api/.venv/bin/pytest tests/pipelines/test_agent_memory_decisions.py tests/pipelines/test_agent_memory_proposals.py tests/pipelines/test_agent_memory.py tests/pipelines/test_agent_memory_postgres.py tests/pipelines/test_guardrails_injection.py tests/pipelines/test_agent_evals.py -q --tb=line`

### Isolated PostgreSQL gate

Provision an ephemeral Postgres 16 database named `brasaland_agent_memory_test` and set `AGENT_MEMORY_TEST_DATABASE_URL` to that database only. The suite refuses `brasaland` and any name without `test`. Example container:

`docker run -d --name brasaland-agent-memory-test-pg -e POSTGRES_USER=memory_test -e POSTGRES_PASSWORD=memory_test -e POSTGRES_DB=brasaland_agent_memory_test -p 55432:5432 postgres:16-alpine`

Each Postgres test drops and recreates schema `agent_memory` from `20261203230000_create_agent_memory.sql`, then truncates between cases. Shared and production databases are not touched.

`memories_verification_state_check` requires `verification_process is not null` for `verified`, so a null process cannot pass the SQL CHECK.

Exact commands used for acceptance:

`AGENT_MEMORY_TEST_DATABASE_URL=postgresql://memory_test:***@127.0.0.1:55432/brasaland_agent_memory_test services/api/.venv/bin/pytest tests/pipelines/test_agent_memory_postgres.py -q --tb=short`

Result: 15 passed.

`services/api/.venv/bin/pytest tests/pipelines/test_agent_memory.py tests/pipelines/test_agent_memory_proposals.py tests/pipelines/test_agent_memory_decisions.py -q --tb=no`

Result: in-memory / mocked suites passed separately. Combined with guardrails and evals: 94 passed, 1 skipped (live RAG credentials unset). The Postgres skips are gone when the isolated URL is set.

## Acceptance

PASS for isolated PostgreSQL integration of the memory and proposal lifecycle. Shared-database migration and merge to `main` remain unauthorized.

## Answer-path read

`services/agent/memory/context.py` formats active facts and the session pending proposal for `query_node`. Tests: `tests/pipelines/test_agent_memory_context.py` (in-memory / graph doubles; not alone Postgres evidence).

## Local database apply

On 2026-12-04 the migration was applied to the local Docker Postgres 16 container `brasaland-dev-postgres` (database `brasaland` on `127.0.0.1:5432`). Tables `proposals`, `decisions`, `memories`, `audit_events`, and `consolidations` exist under schema `agent_memory`, with the active-subject and one-pending-session unique indexes. A separate cloud or production database still requires its own explicit authorization before apply.

## Still open

- Cloud/production migration apply only with explicit authorization.
- Scheduled consolidation and automatic verification remain out of scope.
- Staff authentication for `actor_id`, question-scoped category filtering / prompt budget, and Milestone 8 Part 2 harness/realtime work remain out of scope for Part 1.
