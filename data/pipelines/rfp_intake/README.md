# RFP intake pipeline (Part 1)

Dedicated LangGraph under `data/pipelines/rfp_intake/`, separate from the CX/support
agent. Routers only create tickets, enqueue `run_intake`, and query Postgres.

## Flow

`intake_processing` → `classifier` → (`discarded` | `orchestrator` → parallel
`workers` → `synthesizer` → `intake_complete`)

## Part 1 → Part 2 handoff contract

When `status = intake_complete`, Part 2 reads Postgres (same API). Do not
re-parse the PDF. Idempotency key: `ticket_id`.

Persisted fields:

| Field | Location |
| --- | --- |
| `ticket_id` | `tickets.ticket_id` and `synthesizer_payload.ticket_id` |
| `synthesizer_summary` | Marketing-facing paragraph |
| `synthesizer_payload` | JSONB handoff body (below) |
| Department rows | `department_sections` (`prompt_context`, `section_refs`, `key_aspects`, `open_questions`, `suggested_contact_role`) |

### `synthesizer_payload` shape

```json
{
  "ticket_id": "<uuid>",
  "routing_next": "proposal_generation_queue",
  "summary": "...",
  "by_department": [
    {
      "department": "marketing",
      "needs": ["..."],
      "open_questions": ["..."],
      "contact": "Marketing and Digital Experience — Camila Ospina"
    }
  ],
  "readability_estimate": "...",
  "departments_needed": ["marketing", "operaciones", "procurement"],
  "part1_status": "intake_complete",
  "contradictions": [],
  "low_classifier_confidence": false,
  "classifier_confidence": 0.94,
  "classifier_borderline_threshold": 0.7
}
```

`contradictions` are surfaced only — Part 3 arbitration resolves them.
`low_classifier_confidence` is true when classifier confidence is below
`CLASSIFIER_BORDERLINE_CONFIDENCE` (0.70). Borderline RFPs still proceed when
`is_rfp` is true.

Also see `docs/rfp/part1-handoff.md`. Part 2 trigger, statuses, loop config, and
assignment-ticket handoff: `docs/rfp/part2-handoff.md`.

## Partial worker failure (deliberate)

If any department worker fails after `WORKER_MAX_ATTEMPTS` (3) retries, siblings
still finish and successful `department_sections` are kept, but the ticket
**stays `analyzing`** with `pipeline_error` naming the failed departments.
Synthesizer does not run and `intake_complete` is not set. Incomplete handoffs
must not look healthy to Marketing.

## Stalled indication

`GET /rfp/tickets/{id}` (and list) sets derived `stalled: true` when:

- `status == analyzing`
- `pipeline_error` is null
- age since `analyzing_at` ≥ `RFP_STALL_THRESHOLD_SECONDS` (default **900**)

No new status values. Tickets with `pipeline_error` are failure-visible via that
field (not labeled stalled).

## Reprocess

```bash
python3 scripts/rfp_intake_reprocess.py --ticket-id <uuid>
```

Idempotent full re-run of the dedicated graph (not a second API) while the
ticket is still in Part 1 (`analyzing`, `discarded`, or `intake_complete`)
and no section has `draft_content` or `evaluation_results`. That run replaces
department sections, overwrites synthesizer fields, and clears prior errors on
success. Concurrent tickets remain independent.

Once the ticket has left `intake_complete`, or a section already holds Part 2
output, reprocess raises `ReprocessRefused`, leaves the row unchanged, and
does not write `pipeline_error`. The orchestrator deletes every department
row; refusing before that delete is what keeps drafts. Merging drafts into
the replacement rows would change Part 1's behavior for tickets that have not
started Part 2.

## Statuses

Part 1 only: `analyzing` | `intake_complete` | `discarded`.

## HTTP endpoints (existing FastAPI app)

Staff Bearer token required (same as `/suppliers`).

| Method | Path | Result |
| --- | --- | --- |
| `POST` | `/rfp/upload` | multipart field `file`; `202` `{ticket_id, status}` (`analyzing`). Intake runs on a daemon thread (not FastAPI `BackgroundTasks`) so the request can close and a second upload is not blocked on TinyDB auth. |
| `GET` | `/rfp/tickets/{ticket_id}` | ticket, metadata, departments, synthesizer payload, `stalled` |
| `GET` | `/rfp/tickets?limit=&status=` | newest first; includes `client_name` when metadata exists |

Errors use `{ "detail": ... }`: `401` unauthenticated, `400` bad PDF (type/size/magic), `404` unknown ticket, `500` storage unavailable.

## Environment variable names

Set in the ignored root `.env` (or process env). Names only:

- `DATABASE_URL` — PostgreSQL URL (SQLModel source of truth for `rfp_intake`)
- `BRASALAND_ROOT` — repository root (PDF store, pipeline imports)
- `GENERATION_MODEL` / `GENERATION_BASE_URL` / `GENERATION_API_KEY` — chat JSON; if the last two are empty, the embedding base URL and key are used
- `EMBEDDING_MODEL` / `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY`
- `RFP_MAX_UPLOAD_BYTES` — default 10485760
- `RFP_STALL_THRESHOLD_SECONDS` — default 900
- `JWT_SECRET` — staff tokens (API default is local-dev only)

Do not `source` `.env` in zsh. The API loads it via `app.config` (`override=False`). uvicorn `--env-file` also works and does not override variables already in the process environment.

## Local run (zsh)

Checkout paths that contain `:` break `uv run` (`uv` treats `:` as a PATH separator). Use the venv binaries, or a symlink without a colon (`ln -sfn "$PWD" /tmp/brasaland-m9-repo`).

Postgres: local Docker `brasaland-dev-postgres` on `127.0.0.1:5432` (user/password `postgres`). This host often has no `psql` binary; use `docker exec`. Create an empty database, then apply RFP migrations **in filename order**:

```bash
# example empty database name; do not apply to a shared remote
docker exec brasaland-dev-postgres psql -U postgres -c 'CREATE DATABASE brasaland_rfp_part1;'

docker exec -i brasaland-dev-postgres psql -U postgres -d brasaland_rfp_part1 \
  < services/api/supabase/migrations/20261206194500_create_rfp_intake.sql
docker exec -i brasaland-dev-postgres psql -U postgres -d brasaland_rfp_part1 \
  < services/api/supabase/migrations/20261206200000_rfp_tickets_pipeline_failure.sql
docker exec -i brasaland-dev-postgres psql -U postgres -d brasaland_rfp_part1 \
  < services/api/supabase/migrations/20261206210000_rfp_orchestrator_workstreams.sql
docker exec -i brasaland-dev-postgres psql -U postgres -d brasaland_rfp_part1 \
  < services/api/supabase/migrations/20261210040000_rfp_approval_foundations.sql
```

API (new zsh, do not `source .env`):

```bash
export DATABASE_URL='postgresql://postgres:postgres@127.0.0.1:5432/brasaland_rfp_part1'
export BRASALAND_ROOT="$PWD"
cd services/api
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file ../../.env
```

In another shell, seed TinyDB staff (demo values are documented in `uis/backoffice/README.md`) and start the backoffice:

```bash
cd services/api && .venv/bin/python -m app.seed
cd uis/backoffice && npm install && npm run dev
```

Open `http://127.0.0.1:3001/rfp` after sign-in. Upload PDFs from `rfp-requests/brasaland/`. Runtime copies land in `data/raw/rfp/` (gitignored).
