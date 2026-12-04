# Agent memory CI — 2026-12-04

Workflow: `.github/workflows/agent-memory.yml`.

## What it runs

Isolated PostgreSQL 16 (`brasaland_agent_memory_test`) plus:

```bash
services/api/.venv/bin/pytest \
  tests/pipelines/test_agent_memory_postgres.py \
  tests/pipelines/test_agent_memory.py \
  tests/pipelines/test_agent_memory_proposals.py \
  tests/pipelines/test_agent_memory_decisions.py \
  tests/pipelines/test_agent_memory_context.py \
  -q --tb=short
```

`AGENT_MEMORY_TEST_DATABASE_URL` points only at the ephemeral test database. Shared databases named `brasaland` are refused by the Postgres suite.

## Local command

Same as CI after starting an isolated Postgres 16 database and exporting `AGENT_MEMORY_TEST_DATABASE_URL`. Prefer `services/api/.venv/bin/pytest` when the checkout path contains a colon (`uv run` fails on that separator).

Guardrail acceptance remains `.github/workflows/guardrails.yml` and is unchanged.
