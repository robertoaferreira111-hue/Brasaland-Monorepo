# ADR 0001 — Memory backend

- Status: accepted and implemented on `feature/agent-memory`
- Date: 2026-12-03
- Branch: `feature/agent-memory` from `3ee33144e6616beb136b4006890292cbdf4ec050`

## Decision

Postgres schema `agent_memory` is the only store for pending proposals, decisions, approved facts, audit events, and consolidation rows.

## Options

### Postgres

Already used for telemetry, `reporting`, `job_runs`, and `dlq_tasks` through `DATABASE_URL` and `psycopg.connect`. Migrations are SQL files in `services/api/supabase/migrations/`. There is no pool in the API. Transactions, row locks, check constraints, and partial unique indexes are already the pattern (`idx_job_runs_one_processing`, one running pipeline).

Approved facts need structured fields, one active row per location, category, and subject, and an approval that commits the new fact, the superseded row, and the audit row together or commits none of them. Postgres does that.

### Redis

`REDIS_URL` points at logical database 0, which is the Celery broker and result backend. A pending-proposal key would be a second source of truth next to an approved row in Postgres, or it would put durable facts on a broker. A flush or an eviction drops pending state that the next HTTP request must still see. Redis is a poor audit log. This design does not use it for memory.

### Qdrant collection

`brasaland_knowledge` is the four manuals, Cosine, dimension 1024, written by `data/process/rag.py` and read by `data/pipelines/rag.py`. A collection such as `brasaland_agent_memory` would search by vector. The memory read is by canonical restaurant, category, and subject. Several subjects may be active for one restaurant. Vectors would copy the Postgres text and could drift from it. Rejected rows would have to be deleted from Qdrant or they could be retrieved. This design does not add a collection.

### Hybrid

Postgres as source of truth plus Redis for pending rows, or plus Qdrant for search, means two writers. A crash between them leaves a pending key without a row, or a vector without an active row. The briefing's consolidation grain does not need semantic search. Hybrid is rejected.

### TinyDB

The supplier directory and the incident file use TinyDB JSON under the API. It has no multi-row transaction and no partial unique index. It is not the memory store.

## Consequences

Prompt 2 adds one migration and calls `psycopg.connect` the way `app/dlq.py` does. No new package. `brasaland_knowledge` is not written by the memory path. Redis configuration stays the queue.
