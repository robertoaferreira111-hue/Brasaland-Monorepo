# RFP approval & completion (Part 3)

Human-in-the-loop approval for Part 2 drafts. Code lives under
`data/pipelines/rfp_approval/`. HTTP routes stay on `services/api` `/rfp/*`.
The Marketing backoffice UI is `uis/backoffice` `/rfp/[ticketId]`.

## Flow

```text
Part 2 ticket (under_evaluation | needs_human_review)
        │
        ▼
 start_approval ──► per-department thread ──► present (interrupt)
        │                                         │
        │                    approve / reject / request_changes
        │                                         │
        │                              request_changes ──► regenerate ──► present
        │                                         │
        ▼                                         ▼
 coordinator (assess → arbitrate → ceo_gate → readiness)
        │
        ├── not ready → stay waiting_for_approval
        └── ready → synthesize_document → done
```

- **Parallel departments.** Each active department has its own LangGraph thread
  (`rfp-{ticket_id}:{department_id}`). Approving one department does not unblock
  another’s interrupt.
- **Coordinator thread.** `rfp-{ticket_id}:coordinator` runs arbitration and the
  CEO gate without mixing into department checkpoints.
- **Checkpointing.** Postgres schema `rfp_checkpoint` (qualified SQL). State is
  namespaced by ticket and department so concurrent tickets never share rows.

## Statuses (Part 3)

| Status | When |
| --- | --- |
| `waiting_for_approval` | Approval started; humans or CEO still open |
| `done` | Final proposal stored; ticket closed |

Entry from Part 2: `under_evaluation` or `needs_human_review` only.

## Conflict triggers (BRIEFING §7)

| Trigger | Arbiter | Resolution |
| --- | --- | --- |
| `cost-vs-feasibility` | Camila Ospina | Force `request_changes` on mismatched sections |
| `setup-sla-breach` | Felipe Guerrero (escalate to Camila) | Force `request_changes` until ≥10 business days |
| `ceo-threshold` | Mariana Restrepo | Block synthesis until CEO approve / reject |

Natural drafts rarely fire the first two. Fixture simulations live in
`tests/pipelines/test_rfp_approval_trigger_simulation.py` (labeled simulation).

## Readiness reasons

The coordinator refuses synthesis while any reason remains. Plain-language
clearing text for the UI is in `uis/backoffice/lib/rfpApprovalDisplay.ts`.
Typical codes: pending department approvals, `annual_value_unknown`, CEO
pending, unresolved arbitration, a rejected section.

## How to run tests

Isolated Postgres whose name contains `test` (never `brasaland`):

```bash
export RFP_INTAKE_TEST_DATABASE_URL='postgresql://rfp_test:rfp_test@127.0.0.1:5432/brasaland_rfp_approval_test'
export REDIS_URL='redis://127.0.0.1:6379/0'
services/api/.venv/bin/pytest tests/pipelines/test_rfp_*.py -q --tb=short
# from services/api:
.venv/bin/pytest tests/test_rfp_intake_api.py tests/test_rfp_response_api.py tests/test_rfp_approval_api.py -q --tb=short
# backoffice:
cd uis/backoffice && npm run test:rfp-display
```

Prefer the venv binaries when the checkout path contains a colon (`uv run` fails).

## Live end-to-end script

```bash
export RFP_INTAKE_TEST_DATABASE_URL='postgresql://…/brasaland_rfp_part3_live_test'
services/api/.venv/bin/python scripts/rfp_part3_e2e_live.py
```

Labeled LIVE. Rebuilds schemas unless `--skip-reset`. Counts model calls.
Refuses any database name that does not contain `test`.

## Migrations

Apply `RFP_MIGRATIONS` in
[`data/pipelines/rfp_intake/migrations.py`](../rfp_intake/migrations.py) in order
(Part 1 foundations through Part 3 review-record columns). The API does not
auto-migrate; tests and the live script apply the tuple.

## Known limitations

- Staff JWT does not map to department owners or the CEO; actors are explicit
  inputs validated against config.
- Annual value uses the budget-range midpoint when parseable; manual values are
  Camila-only and are labeled test inputs in demos.
- `cost-vs-feasibility` and `setup-sla-breach` need structured draft facts;
  natural drafts often leave them `not_evaluable` / `not fired`.
- Regenerating after `request_changes` is asynchronous on the HTTP API (202);
  overview exposes `regenerating` and `regeneration_error`.
