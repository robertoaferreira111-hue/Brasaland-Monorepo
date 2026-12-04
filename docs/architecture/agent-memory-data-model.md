# Operational memory data model

Schema `agent_memory` on the existing Postgres database (`DATABASE_URL`). The SQL file is `services/api/supabase/migrations/20261203230000_create_agent_memory.sql`. It creates the schema and revokes `public`. It has not been applied.

Connections follow `services/api/app/dlq.py`: one `psycopg.connect` per transaction. Prompt 2 does not add a pool.

Several active facts may share a restaurant and a category. They may not share a subject. Superseded and expired rows keep the old wording. Rejected proposals never become `memories` rows.

## Identity

| Column | Rule |
| --- | --- |
| `location_key` | One of the 14 canonical labels in root `CONTEXT.md`. |
| `category` | `hours`, `suppliers`, `known_incidents`, `procedure_exceptions`, `communication_preferences`. |
| `subject_key` | Slug of the subject label. Pattern `^[a-z0-9]+(?:-[a-z0-9]+){0,6}$`, length 3 to 64. |
| `subject_display` | Subject as approved (`vegetable supplier`, `weekend closing`). |

Partial unique index on `(location_key, category, subject_key)` where `status = 'active'`.

A correction reuses `subject_key`. The new active row points at the old row through `supersedes_memory_id`. The old row becomes `superseded` and keeps its key. The server slugifies the subject. It does not accept a second spelling as the same key.

## `proposals`

| Column | Notes |
| --- | --- |
| `proposal_id` | UUID primary key. |
| `session_id` | `[A-Za-z0-9_-]{1,64}`. Conversation key, not a person id. |
| `operation` | `create` or `supersede`. |
| `location_key` | Canonical restaurant label. |
| `category` | Allowlisted category. |
| `subject_key`, `subject_display` | The one subject this proposal changes. |
| `proposed_text` | Full replacement text for that subject only. |
| `language` | `en` or `es`. |
| `rationale` | Why this turn is memorable. No customer or payroll payload. |
| `target_memory_id` | Active row for this subject. Null when no active row exists. |
| `verification_status` | `unverified`, `source_supported`, or `verified`. Approval writes `unverified`. |
| `verification_ref` | Optional provenance, such as an incident id or a manual section. Null when the manager cited nothing. The reference does not set the status. |
| `status` | `pending`, `approved`, `rejected`, `edited`, `discarded`. |
| `supersedes_proposal_id` | Set on a revision of an edited proposal. |
| `origin_trace_id` | Trace that created the proposal. |
| `created_at`, `updated_at`, `pending_until` | `pending_until` is `created_at` plus 7 days. |

Partial unique index on `session_id` where `status = 'pending'`.

If `subject_key` already has an active row, the operation is `supersede` for that row even when the model said `create`. Other subjects at that restaurant stay untouched.

## `decisions`

| Column | Notes |
| --- | --- |
| `decision_id` | UUID primary key. |
| `proposal_id` | Proposal that was open for this session. |
| `session_id` | Must equal the proposal's `session_id`. |
| `actor_id` | Null in this milestone. The agent route has no authenticated principal. |
| `actor_type` | `unauthenticated_session`. |
| `outcome` | `approve`, `reject`, `edit`, `ambiguous`, `discard`. |
| `trace_id` | Request that produced the outcome. |
| `decided_at` | `timestamptz`. |

`ambiguous` does not change `proposals.status`. The other outcomes update the proposal in the same transaction as the decision insert.

## `memories`

| Column | Notes |
| --- | --- |
| `memory_id` | UUID primary key. |
| `location_key`, `category`, `subject_key`, `subject_display` | Identity. |
| `fact_text` | Approved wording for that subject. |
| `language` | `en` or `es`. |
| `status` | `active`, `superseded`, `expired`. |
| `verification_status` | `unverified` on approval. `source_supported` only when one of the four manuals states this fact. `verified` only after `authoritative_manual_reconfirmation` re-reads that manual. The graph does not call the transition. |
| `verification_ref` | On approval, optional provenance such as an incident id. After `source_supported` or `verified`, `manual:<document>`. An incident id does not mean the reported cause is correct. |
| `verification_process` | Null unless the status is `verified`, where it is `authoritative_manual_reconfirmation`. |
| `verification_updated_at` | Timestamp of the last accepted verification transition. Null while `unverified`. |
| `proposal_id` | Proposal that was approved. |
| `origin_trace_id` | Trace that created the proposal. |
| `approved_session_id` | Session that approved it. Not a staff id. |
| `actor_id` | Null in this milestone. |
| `actor_type` | `unauthenticated_session`. |
| `approved_at`, `created_at`, `updated_at` | `timestamptz`. |
| `version` | 1, then previous version plus one on supersession. |
| `supersedes_memory_id`, `superseded_by_memory_id` | Version chain for this subject only. |
| `review_due_at` | 90 days after approval for `hours` and `suppliers`. Null otherwise. Not an expiry. |
| `expires_at` | Set only when an approved action expires the row. |

## `audit_events`

Append-only. The event points at ids. It does not copy fact text. It never stores a refused prohibited sentence.

| Column | Notes |
| --- | --- |
| `event_id`, `occurred_at` | UUID and `timestamptz`. |
| `event_type` | `proposal_created`, `approved`, `rejected`, `edited`, `discarded`, `ambiguous`, `superseded`, `expired`, `consolidated`, `refused_prohibited`, `refused_location`, `duplicate_noop`, `pending_expired`, `storage_failed`. |
| `proposal_id`, `memory_id` | Null when that row was not written. |
| `session_id` | Conversation. Null only when the request had no valid session. |
| `actor_id` | Null in this milestone. |
| `actor_type` | `unauthenticated_session`, or null on `storage_failed` before a session was accepted. |
| `outcome`, `reason_code` | Short codes such as `payroll`, `customer_pii`, `unknown_location`, `ambiguous_location`, `one_off`, `no_session`. |

## `consolidations`

One row per subject touched inside an approval transaction, or per approved expiry.

| Column | Notes |
| --- | --- |
| `consolidation_id` | UUID primary key. |
| `location_key`, `category`, `subject_key` | The subject that was consolidated. |
| `trigger` | `approval` or `review`. |
| `action` | `created`, `superseded`, `expired`, `noop`. |
| `source_memory_id` | Previous active row for that subject, if any. |
| `result_memory_id` | Row active after the action, if any. |
| `proposal_id` | Set for `approval`. |
| `started_at`, `finished_at` | `timestamptz`. |

## Retrieval columns

Ordinary reads return `memory_id`, `location_key`, `category`, `subject_key`, `subject_display`, `fact_text`, `language`, `verification_status`, `version`, and `approved_at` where `status = 'active'` and (`expires_at` is null or still in the future). Superseded, expired, pending, rejected, edited, and discarded records are not in that result. They remain in the tables for an operator reading Postgres. There is no manager-facing history route in this milestone.

## What is not stored

- Transcripts, manual chunks, or MCP payloads.
- Brasa Points customer fields, payroll, or a one-off complaint body.
- A prohibited attempt as a proposal row.
- Telemetry `location_id` values.
- Embeddings, Redis keys, or Qdrant points.
