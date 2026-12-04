# ADR 0005 — Consolidation and cleanup

- Status: accepted and implemented on `feature/agent-memory`
- Date: 2026-12-03

## Decision

Consolidation groups by `location_key` + `category` + `subject_key` and runs inside the approval transaction.

The manager approves the full revised text for that subject. The previous version of that subject becomes `superseded` and keeps its `fact_text` and `subject_key`. The new row's `version` is the old version plus one. A matching text does not insert a duplicate.

A vegetable-supplier correction does not replace the meat-supplier row. A weekend-closing correction does not replace weekday closing.

Rejected, pending, edited, and discarded proposals are never copied into `memories`.

## Review

`hours` and `suppliers` set `review_due_at` to 90 days after approval. The mark is not an expiry. The row stays `active` until a new approval supersedes it or an approved action sets `expired`.

`known_incidents`, `procedure_exceptions`, and `communication_preferences` have no `review_due_at`. They end only by supersession or an approved expiry.

Pending proposals expire 7 days after `created_at`. That is a lifecycle decision. An expired proposal is discarded and cannot be approved afterward. The discard does not create or delete an active memory.

This phase adds no scheduler. Expiry of an active row happens inside an approval transaction. Stale pending rows are discarded when that session touches them.

## Consequences

Prompt 2 implements consolidation only as part of approving one subject. It does not delete superseded rows. It does not expire active rows on read.
