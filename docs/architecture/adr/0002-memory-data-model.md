# ADR 0002 — Memory data model

- Status: accepted and implemented on `feature/agent-memory`
- Date: 2026-12-03

## Decision

Five tables in schema `agent_memory`: `proposals`, `decisions`, `memories`, `audit_events`, `consolidations`.

Identity of an active fact is `(location_key, category, subject_key)`. A restaurant may have several supplier facts and several hours facts at once. One active row per subject. The partial unique index enforces that.

`location_key` is one of the 14 canonical labels in root `CONTEXT.md`. `subject_key` is the server-built slug of the subject label. Corrections reuse the key. The new version supersedes the old row. The key on the old row does not change.

## Actor columns

`session_id` is the conversation. `actor_id` is nullable and is null in this milestone. `actor_type` is `unauthenticated_session`. Those columns are on decisions, memories, and audit events. They do not imply a staff login exists.

`verification_status` has three values. Approval sets `unverified`: the manager allowed storage and no independent evidence is claimed. `source_supported` means one of the four manuals states the specific fact. `verified` means `authoritative_manual_reconfirmation` re-read that manual and the fact was still there. `verification_ref` on approval is provenance. An incident id does not set either higher status and does not prove the reported cause. `transition_verification` is the only writer of the two higher statuses, and the graph does not call it.

## Status

Proposals: `pending`, `approved`, `rejected`, `edited`, `discarded`.

Memories: `active`, `superseded`, `expired`.

At most one `pending` proposal per `session_id`. `pending_until` is seven days after creation.

## Consequences

A vegetable-supplier approval does not update the meat-supplier row. Rejected text never becomes a memory. Audit events store ids and reason codes, not prohibited bodies. Prompt 2 writes the migration and does not apply it until asked.
