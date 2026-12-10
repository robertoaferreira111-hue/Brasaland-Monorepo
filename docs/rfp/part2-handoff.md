# Part 2 → Part 3 handoff contract

Part 2 starts from an `intake_complete` ticket (Part 1 handoff:
[`part1-handoff.md`](part1-handoff.md) / [`data/pipelines/rfp_intake/README.md`](../../data/pipelines/rfp_intake/README.md)).
It does not re-parse the PDF.

## Trigger

Staff Bearer auth, same `/rfp` router:

| Method | Path | Result |
| --- | --- | --- |
| `POST` | `/rfp/tickets/{ticket_id}/generate` | Claims `intake_complete` → `drafting`, starts `run_response` on a **daemon thread** (same mechanism as Part 1 upload / `run_intake`), returns `202` `{ticket_id, status}`. |

Claim failures return `detail: {code, message}`:

| `code` | Meaning |
| --- | --- |
| `not_found` | Unknown ticket (`404`) |
| `discarded` | Discarded in Part 1 |
| `failed` | `pipeline_error` set |
| `stalled` | Still analyzing past `RFP_STALL_THRESHOLD_SECONDS` |
| `already_claimed` | Already in a Part 2 status |
| `not_intake_complete` | Not ready for Part 2 |
| `missing_routing_flag` | `routing_next` ≠ `proposal_generation_queue` |

The router only claims and enqueues. Pipeline logic lives under
`data/pipelines/rfp_response/` (`loop.run_response`).

## Statuses (Part 2)

| Status | When |
| --- | --- |
| `drafting` | Claim succeeded; generators running |
| `under_evaluation` | Evaluation / regeneration in progress; **also** the terminal status when every section passes (no new status) |
| `needs_human_review` | At least one section hit the iteration cap or an infrastructure error |

Part 3 statuses (`waiting_for_approval`, `done`) are set only by the approval
package (`data/pipelines/rfp_approval/`). See
[`../pipelines/rfp_approval/README.md`](../../data/pipelines/rfp_approval/README.md)
and [`part3-traceability.md`](part3-traceability.md).

## Loop and config

- Entry: `run_response(ticket_id)` — claim (unless already claimed), draft each needed department, evaluate with the three parallel evaluators, regenerate on content failure.
- `RFP_RESPONSE_MAX_ITERATIONS` (default **3**): `iterations` = number of **failed** evaluations. Limit 3 ⇒ at most 3 evaluations and 2 regenerations. First-pass success stores `iterations = 0`.
- Infrastructure errors (LLM / timeout / malformed reply) in generator or evaluator are **retried once**, never count as a pass, and never consume an iteration. Persistent failure flags the section for human review; siblings continue.
- Department loops run concurrently with separate DB sessions.
- Exhaustion: last draft + `EvaluationResult` kept; section `needs_human_review: true`; ticket → `needs_human_review`; section still in the handoff. Ticket is never discarded.

## Persistence

Per active `department_sections` row:

- `draft_content` — latest draft
- `evaluation_results` — full `EvaluationResult` JSON (`overall_pass`, `iterations`, `final`, `needs_human_review`, `attempts[]`, evaluator payloads, `feedback_for_generator`)
- `approval_status` — `pending`

## Assignment tickets

`assignment_tickets(ticket_id)` / GET detail `assignment_tickets`:

```json
{
  "department": "operaciones",
  "assigned_content": "…",
  "evaluation": { "iterations": 1, "final": true, "needs_human_review": false, "attempts": [], "...": "..." },
  "approval_status": "pending"
}
```

Capped sections still ship.

## Completion derivation (no new columns)

GET detail / list expose `part2_progress`:

| `state` | Meaning |
| --- | --- |
| `running` | `drafting` / `under_evaluation` and not all sections final |
| `complete` | `under_evaluation` and every active section `final` + `overall_pass` |
| `needs_review` | Ticket `needs_human_review` |
| `stalled` | Part 2 in-flight past `RFP_STALL_THRESHOLD_SECONDS` |

Also: `average_iterations` across stored section evaluations.

## Regeneration

On a content failure the generator receives the **previous draft** plus
`feedback_for_generator`, and is instructed to revise in place (keep passing
passages; fix only cited failures). Relevance judges substance of supplied
`key_aspects` / `open_questions`, not verbatim wording.

## Environment names

In addition to Part 1 LLM / `DATABASE_URL` / `RFP_STALL_THRESHOLD_SECONDS`:

- `RFP_RESPONSE_MAX_ITERATIONS` — default 3
- `RFP_RESPONSE_MAX_FLESCH_KINCAID_GRADE` / `RFP_RESPONSE_MAX_GUNNING_FOG`
- `RFP_FX_COP_PER_USD` — optional
- `RFP_RESPONSE_COMPETITOR_NAMES` — optional
- `RFP_RESPONSE_MAX_CONCURRENT_LLM` — default 4; process-wide chat call cap
- `RFP_RESPONSE_LLM_429_RETRIES` — default 3; bounded waits inside `chat_json` on HTTP 429
- `RFP_RESPONSE_LLM_429_BACKOFF_SECONDS` — default 2; base backoff (×2 each wait)

## Submission evidence

Live EvaluationResult examples, Phase 4b iteration stats, and the forced-exhaustion
demo are recorded in [`part2-evidence.md`](part2-evidence.md). CI notes (including
Part 2 API coverage) are in [`rfp-intake-ci.md`](rfp-intake-ci.md).
