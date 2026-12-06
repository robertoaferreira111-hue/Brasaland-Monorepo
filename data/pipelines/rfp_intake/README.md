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

Also see `docs/rfp/part1-handoff.md`.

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

Idempotent full re-run of the dedicated graph (not a second API): replaces
department sections, overwrites synthesizer fields, clears prior errors on
success. Concurrent tickets remain independent.

## Statuses

Part 1 only: `analyzing` | `intake_complete` | `discarded`.
