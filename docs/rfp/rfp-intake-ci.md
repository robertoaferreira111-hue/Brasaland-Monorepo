# RFP intake CI — 2026-12-07

Workflow: `.github/workflows/rfp-intake.yml`.

## What it runs

Isolated PostgreSQL 16 (`brasaland_rfp_intake_test`) and Redis 7. Importing the FastAPI app requires `REDIS_URL` (Celery). Then:

```bash
services/api/.venv/bin/pytest tests/pipelines/test_rfp_*.py -q --tb=short
```

from the repository root, then:

```bash
timeout 480 .venv/bin/pytest \
  tests/test_rfp_intake_api.py \
  tests/test_rfp_response_api.py \
  tests/test_rfp_approval_api.py \
  -q --tb=short \
  -k "not without_stubbing_run_intake"
```

from `services/api/`, excluding the two `without_stubbing_run_intake` cases that run live MarkItDown on a worker thread (those hung in GitHub Actions; convert coverage stays in `tests/pipelines/test_rfp_*.py`). The step includes Part 2 `test_rfp_response_api.py`, Part 3 `test_rfp_approval_api.py`, and is wall-clock bounded with `timeout 480`. `RFP_INTAKE_TEST_DATABASE_URL` points only at the ephemeral test database. Shared databases named `brasaland` are refused by the Postgres suite. The backoffice job runs `npm run test:rfp-display` (including Part 3 approval display helpers) and `tsc --noEmit` in `uis/backoffice/`.

## Local command

Same as CI after starting isolated Postgres 16 and Redis, then exporting `RFP_INTAKE_TEST_DATABASE_URL` and `REDIS_URL`. Prefer `services/api/.venv/bin/pytest` when the checkout path contains a colon (`uv run` fails on that separator).

Guardrail and agent-memory acceptance remain `.github/workflows/guardrails.yml` and `.github/workflows/agent-memory.yml` and are unchanged.
