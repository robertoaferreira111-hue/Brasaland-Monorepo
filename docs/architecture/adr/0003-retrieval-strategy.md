# ADR 0003 — Retrieval strategy

- Status: accepted and implemented on `feature/agent-memory`
- Date: 2026-12-03
- Updated: 2026-12-04 (answer-path load)

## Decision

Ordinary retrieval reads Postgres rows with `status = 'active'` and no `expires_at` in the past, filtered by canonical `location_key` and, when the question names them, `category` and `subject_key`.

`query_node` calls `load_answer_memory_context` before the existing `generate_answer` call. When the current message names exactly one of the 14 restaurants, active unexpired facts for that restaurant are appended to the generation boundary as untrusted chunks (`source_document = agent-memory-active`). City-only, unknown, or multi-restaurant messages load no restaurant-specific memory.

When a valid `session_id` is present, the session-owned pending proposal (after the seven-day next-touch discard) is appended as a separate untrusted chunk (`source_document = agent-memory-pending`). It is labeled unapproved and non-operational. Other sessions' proposals are never loaded.

Superseded, expired, pending, rejected, edited, and discarded rows are excluded from active fact chunks. They stay in the tables for an operator. There is no manager-facing history route.

The read is not a vector search and does not touch `brasaland_knowledge`.

## Conflicts

The unique index allows one active row per subject, so a normal read cannot return two current texts for the same subject. If it did, the answer-path formatter emits a conflict chunk and quotes neither text.

When the question names a category and not a subject, every active subject for that restaurant may be loaded; the answer must list subjects separately and must not pick a sibling subject to fill a gap.

A pending proposal is shown only to its `session_id`, and only as not yet approved.

## Wording

`unverified` facts are described as manager-approved memory. A stored source reference may be mentioned as provenance, not as proof. `source_supported` may say the cited source states the fact, and must not call it verified. Only `verified` may be stated as an established operational fact. None of the three is company policy.

## Consequences

Tool-only turns do not enter `query_node` and do not load answer-path memory. Retrieval failure yields empty memory context and does not block the ordinary answer. Retrieval never writes an active memory.
