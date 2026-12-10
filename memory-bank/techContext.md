# Technical context

Facts in this file were checked against the repository on `main` after PR #6 and PR #8. Company facts belong in `CONTEXT.md`, `Supplier-Directory-CONTEXT.md`, and `memory-bank/projectbrief.md`. If a command or path is not listed here, do not invent it.

## Stack that is declared

There is no root workspace file and no `workspaces` field in the root `package.json`. Each manifest stands alone.

| Location | Declared stack |
| --- | --- |
| Repo root, package name `brasaland-operations` | TypeScript `^5.8.2` and `tsx` `^4.19.3` (devDependencies). Milestone 2 utilities under `src/`. |
| `tsconfig.json` | Target `ES2022`, `module` `ESNext`, `strict` true, `noEmit` true, `rootDir` `src`, `include` `src/**/*.ts`. Excludes `uis`, `packages`, `agents`, `skills`. |
| `uis/website`, package name `brasaland-website` | Next.js App Router + React 19 + Tailwind v4 public site (Stage 6 port). See `uis/website/README.md`. |
| `uis/backoffice`, package name `brasaland-backoffice` | Next.js App Router + React 19 + TypeScript + Tailwind v4 staff desk (supplier directory, auth, account, password flows, telemetry, reporting, knowledge, **RFP intake** `/rfp`), served on port **3001**. |
| `services/api`, package name `brasaland-supplier-api` | FastAPI + Pydantic + PyJWT + TinyDB + Uvicorn. Python `>=3.12`. Managed with **uv** (`pyproject.toml` + `uv.lock`). |
| `packages/shared/package.json` | `@repo/shared-types`. Empty scripts. |
| `.devcontainer/devcontainer.json` | Ubuntu 24.04, Python 3.12, Node 22. Forwarded ports 3000, 8000, 5678. |

## Commands that exist

| Command | Where | Source |
| --- | --- | --- |
| `npm run typecheck` | Repo root | `tsc --noEmit` on `src/` only |
| `npm run demo` | Repo root | `node --import tsx src/demo.ts` |
| `npm run dev` / `npm run build` / `npm run start` | `uis/website/` | Next.js public site on port **3000** |
| `npm run verify:validation` | `uis/website/` | Brasa Points validation parity checks |
| `npm run dev` / `npm run build` / `npm run start` | `uis/backoffice/` | Next.js staff desk on port **3001** |
| `npm run test:rfp-display` | `uis/backoffice/` | Node test runner for RFP display/polling/PDF checks |
| `.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file ../../.env` | `services/api/` | Local API when `uv run` fails because the checkout path contains `:` |
| `uv sync` | `services/api/` | Install API + dev deps from lockfile |
| `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000` | `services/api/` | Run API (add `--reload` for local dev) |
| `uv run seed` | `services/api/` | Idempotent supplier + demo staff seed |
| `uv run pytest` | `services/api/` | API test suite (`tests/`) |
| `uv run pytest --cov=app --cov-report=term-missing` | `services/api/` | Same suite with pytest-cov terminal report |
| `docker compose up --build` | Repo root | Local multi-service stack (`docker-compose.yml`) |
| `docker compose -f docker-compose.prod.yml up --build` | Repo root | Production-oriented Compose (`docker-compose.prod.yml`) |

There is still **no** root lint script. Do not invent `npm run lint`. Docker Compose is on `main` (PR #20): services cover API, website, backoffice, and talent.

## Support agent guardrails

The manager support graph is `services/agent/`. `POST /agent/query` accepts `question` and an optional `session_id`. `GET /agent/sessions/{session_id}/guardrails` returns `security`, `content`, `structural`, and `redirects`. The design is in `docs/agent/guardrails.md`. The acceptance command, from the repo root, is `services/api/.venv/bin/pytest tests/pipelines/test_guardrails_injection.py -q --tb=short` after `uv sync --frozen --python 3.12 --project services/api`. `uv run` fails when the checkout path contains a colon. CI is `.github/workflows/guardrails.yml`. The knowledge route still uses the salesperson prompt in `data/pipelines/rag.py`.

## Support agent operational memory

PostgreSQL schema `agent_memory` (migration `services/api/supabase/migrations/20261203230000_create_agent_memory.sql`) is the durable store for proposals, decisions, memories, audit events, and consolidations. Package code lives in `services/agent/memory/`. Design notes and ADRs are under `docs/architecture/`. The agent uses `DATABASE_URL` via `psycopg` for memory reads/writes; company RAG remains `brasaland_knowledge` only. Local acceptance: set `AGENT_MEMORY_TEST_DATABASE_URL` to an isolated database whose name contains `test` (never `brasaland`), then `services/api/.venv/bin/pytest tests/pipelines/test_agent_memory*.py -q --tb=short`. CI is `.github/workflows/agent-memory.yml` (see `docs/agent/memory-ci.md`). Applied on 2026-12-04 to local Docker Postgres `brasaland-dev-postgres` / database `brasaland`.

## RFP intake / response / approval (Milestone 9)

Part 1 merged as PR #57 (squash `c2c3f6f`, 2026-12-07). Part 2 merged as PR #59 (merge commit `d1575ef`, 2026-12-09). Part 3 merged as PR #60 (merge commit `682766f`, 2026-12-10). Part 3 package: `data/pipelines/rfp_approval/` (HITL gate, coordinator, synthesis, checkpoint schema `rfp_checkpoint`), HTTP `/rfp/tickets/{id}/approval*`, backoffice `/rfp/[ticketId]`. Migrations: ordered `RFP_MIGRATIONS` in `data/pipelines/rfp_intake/migrations.py` through `20261210090100_rfp_review_record.sql`. Local acceptance: `RFP_INTAKE_TEST_DATABASE_URL` to an isolated DB whose name contains `test` (never `brasaland`); `services/api/.venv/bin/pytest tests/pipelines/test_rfp_*.py` from repo root; intake + response + approval API suites from `services/api`; `uis/backoffice` `npm run test:rfp-display`. Prefer venv binaries when the checkout path contains a colon. Live Parts 1–3 script: `scripts/rfp_part3_e2e_live.py`. Traceability: `docs/rfp/part3-traceability.md`. Approval README: `data/pipelines/rfp_approval/README.md`. CI: `.github/workflows/rfp-intake.yml` (`docs/rfp/rfp-intake-ci.md`). Seed PDFs: `rfp-requests/brasaland/`. Runtime uploads: `data/raw/rfp/` (gitignored).

## What exists on main today (post AUTH PRs)

### `services/api`

- Entry: `app.main:app`
- Health: `GET /health`
- Staff auth: `POST /users`, `POST /auth/login`, `GET /auth/me`, `PUT /profiles/me`, `POST /auth/logout`, `POST /auth/refresh`, password-reset routes (`forgot` / `reset` / change-password)
- Shared error contract + storage hardening (PR #17)
- Suppliers: CRUD-style routes under `/suppliers` (Bearer access token required)
- Storage: TinyDB JSON under `services/api/data/` (gitignored runtime data)
- Demo staff after seed: documented in `uis/backoffice/README.md` / API README

### `uis/backoffice`

- Supplier directory UI protected by `lib/session.ts` (`apiFetch`, 401 → refresh → redirect to login)
- Pages: `/`, `/login`, `/register`, `/forgot-password`, `/reset-password`, `/account/profile`, `/account/change-password`, `/rfp`, `/rfp/[ticketId]`
- Default API base: `http://127.0.0.1:8000` (Codespaces and `?api=` overrides supported)

### `uis/website`

- Public Next.js site (`/`, `/application`) + Brasa Points form; validation in `lib/brasaPoints.ts`

## Monorepo folder conventions

From the root `README.md`:

- Screens → `uis/`
- API / background → `services/` (this repo uses one FastAPI app at `services/api/`)
- Data → `data/{raw,pipelines,process,eval}`
- Product AI → `agents/`, `skills/`, `mcps/`
- Coding-agent config → `.agents/` and `memory-bank/` (not the same as product `agents/` / `skills/`)
- Shared packages → `packages/`, loose assets → `shared/`
- Docs → `docs/`; deploy → `infra/`; scripts → `scripts/`

## CONTEXT.md resolution

- **Keep the root `CONTEXT.md` already on `main`.** Do not replace it with the narrative rewrite from the old `feature/agent-memory-bank` branch.
- Supplier field names, categories, and statuses live in `Supplier-Directory-CONTEXT.md` (pointed to from `CONTEXT.md`).
- `CONTEXT.es.md` remains a template placeholder unless a task explicitly names it.

## Technical constraints

- Company facts in UI or business docs must come from `CONTEXT.md` / `Supplier-Directory-CONTEXT.md`.
- `npm run typecheck` does not cover `uis/` or `services/`.
- Website and backoffice stay separate apps under `uis/`.
- Protected paths are listed in `AGENTS.md`.

## Open questions (still true)

1. **Package manager vs Dev Container.** Devcontainer enables pnpm/uv; day-to-day lockfiles are npm at root/`uis/website`, and uv for `services/api`.
2. **`apps/` versus `uis/`.** Some package READMEs mention `apps/`; the live tree uses `uis/`.
3. **Docker Desktop.** Compose files are on `main`; image builds still need a running Docker engine locally.
