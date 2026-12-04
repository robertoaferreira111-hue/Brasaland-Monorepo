# ADR 0004 — Proposal and authorization lifecycle

- Status: accepted and implemented on `feature/agent-memory`
- Date: 2026-12-03

## Decision

Self-evaluation is the structured object from the single `rag.generate_answer` call in `query_node`. The server writes Postgres. The conversation key is `session_id`. The person is not that key.

`memory_action` is `none`, `propose`, `approve`, `reject`, `edit`, `ambiguous`, or `discard`. Keyword matching is not a decision.

## Rules

- Missing or invalid `session_id`: no proposal and no decision.
- One `pending` proposal per session. Another session cannot read or decide it by `proposal_id`.
- A pending row older than 7 days is expired. That lifecycle rule discards it. The proposal id cannot be approved later, including by a clear approval message.
- `approve` writes one subject's active memory as `unverified` in the same transaction as the decision and the audit row. A source reference stored with it is provenance, not `source_supported` or `verified`.
- `reject` creates no memory.
- `edit` opens a new pending proposal for the same subject. The revision is inactive until approved.
- `ambiguous` leaves the proposal pending.
- `discard` closes it when the manager changes subject without a decision.
- Reusing a `session_id` after the proposal is closed may open a new proposal. The closed id cannot be approved.
- Tool-only paths do not call the model and do not write memory.
- `actor_id` is null. `actor_type` is `unauthenticated_session`.

## Consequences

Pending state survives a new HTTP request and an API restart. It does not survive in `MemorySaver`. Sharing a `session_id` shares the pending proposal. That collision is documented and not solved with a new auth stack.
