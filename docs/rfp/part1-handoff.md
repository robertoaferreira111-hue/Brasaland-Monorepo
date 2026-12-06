# Part 1 → Part 2 handoff contract

Part 1 ends when a ticket reaches `intake_complete` (accepted RFP) or `discarded`
(non-RFP). Part 2 must not re-parse the PDF; it reads PostgreSQL via the same API.

## Accepted RFP (`status = intake_complete`)

| Field | Location | Meaning |
| --- | --- | --- |
| `ticket_id` | `tickets.ticket_id` and `synthesizer_payload.ticket_id` | Idempotency key for Part 2 |
| `synthesizer_summary` | `tickets.synthesizer_summary` | Sales-facing one-paragraph brief |
| `synthesizer_payload` | `tickets.synthesizer_payload` JSONB | Structured handoff body |
| `routing_next` | `synthesizer_payload.routing_next` | Always `proposal_generation_queue` in Part 1 |
| `by_department` | `synthesizer_payload.by_department` | Per-department needs + BRIEFING contact |
| `departments_needed` | `rfp_metadata.departments_needed` | Authoritative department list |
| Department extracts | `department_sections` | `prompt_context`, `section_refs`, `key_aspects`, `open_questions` |
| Partial failures | `synthesizer_payload.worker_failures` | Departments that failed; others may still be present |
| Contradictions | `synthesizer_payload.contradictions` | Surfaced only — not resolved in Part 1 |

### `synthesizer_payload` shape

```json
{
  "ticket_id": "<uuid>",
  "routing_next": "proposal_generation_queue",
  "summary": "...",
  "by_department": [
    {"department": "marketing", "needs": ["..."], "contact": "Marketing and Digital Experience — Camila Ospina"}
  ],
  "readability_estimate": "...",
  "departments_needed": ["marketing", "operaciones", "procurement"],
  "part1_status": "intake_complete",
  "worker_failures": [],
  "contradictions": []
}
```

Part 2 should treat a repeat delivery of the same `ticket_id` as idempotent: upsert
proposal work keyed by `ticket_id` + `department_id`.

## Discarded (`status = discarded`)

No department sections are written. `rfp_metadata.classifier_reason` explains why.
Part 2 must not enqueue proposal work.

## Stalled analyzing tickets

`GET /rfp/tickets/{id}` sets `stalled: true` when `status == analyzing` and
`pipeline_error` is present. Operators reprocess with:

```bash
python3 scripts/rfp_intake_reprocess.py --ticket-id <uuid>
```

## Re-runs

`process_intake` / `run_intake` are idempotent for a ticket: prior department sections
are replaced, synthesizer fields are overwritten, and a successful run clears
`pipeline_error` / `pipeline_failed_at`.
