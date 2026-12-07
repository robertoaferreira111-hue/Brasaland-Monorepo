# Part 1 → Part 2 handoff contract

Canonical copy lives in [`data/pipelines/rfp_intake/README.md`](../../data/pipelines/rfp_intake/README.md).

Part 1 ends when a ticket reaches `intake_complete` (accepted RFP) or `discarded`
(non-RFP). Part 2 must not re-parse the PDF; it reads PostgreSQL via the same API.
Part 2 trigger and handoff to Part 3: [`part2-handoff.md`](part2-handoff.md).

## Accepted RFP (`status = intake_complete`)

| Field | Location | Meaning |
| --- | --- | --- |
| `ticket_id` | `tickets.ticket_id` and `synthesizer_payload.ticket_id` | Idempotency key for Part 2 |
| `synthesizer_summary` | `tickets.synthesizer_summary` | Marketing-facing one-paragraph brief |
| `synthesizer_payload` | `tickets.synthesizer_payload` JSONB | Structured handoff body |
| `routing_next` | `synthesizer_payload.routing_next` | Always `proposal_generation_queue` in Part 1 |
| `by_department` | `synthesizer_payload.by_department` | needs, open_questions, BRIEFING contact |
| `contradictions` | `synthesizer_payload.contradictions` | Surfaced only — Part 3 resolves |
| `low_classifier_confidence` | `synthesizer_payload` | True when confidence &lt; 0.70 |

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

## Discarded (`status = discarded`)

No department sections. Part 2 must not enqueue proposal work.

## Failures vs stalled

- **Worker / pipeline failure:** `status` stays `analyzing`, `pipeline_error` names the problem (including failed department ids). Not `intake_complete`.
- **Stalled:** derived `stalled: true` on GET when analyzing with **no** `pipeline_error` and age ≥ `RFP_STALL_THRESHOLD_SECONDS` (default 900).

```bash
python3 scripts/rfp_intake_reprocess.py --ticket-id <uuid>
```

## Re-runs

`run_intake` is idempotent while the ticket is still `analyzing`, `discarded`,
or `intake_complete` and no section has `draft_content` or `evaluation_results`:
department sections are replaced (not duplicated), synthesizer fields
overwritten, successful runs clear `pipeline_error`.

After the ticket leaves `intake_complete`, or a section already stores Part 2
output, reprocess raises `ReprocessRefused` and does not change the ticket.
The orchestrator deletes department rows, so the refusal happens before that
delete instead of trying to merge drafts back into the replacement rows.
