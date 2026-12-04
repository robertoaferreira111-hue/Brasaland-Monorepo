# Operational memory lifecycle

Pending and approved rows live in Postgres `agent_memory`. `MemorySaver` still checkpoints only the current trace and still dies with the process.

## Graph hook

`query_node` is the only node that calls `rag.generate_answer`. Before that single call, `load_answer_memory_context` resolves at most one restaurant from the current message, loads active unexpired facts for that restaurant, and loads the pending proposal for this `session_id` only (after the seven-day next-touch discard). Active chunks are labeled operational memory with verification and provenance. The pending chunk is labeled unapproved and non-operational. Both enter `model_boundary` as `<untrusted_source>` data. A read failure yields empty memory context and does not block the answer. After the call, the server validates the action and writes Postgres. `synthesize_answer` still runs `review_output` on the delivered text.

A tool-only path never enters `query_node`. It does not load memory, classify a decision, or write a proposal. Coverage of self-evaluation is the set of turns that reach `generate_answer`, not the set of tool mocks.

## Structured result

| Field | Values |
| --- | --- |
| `answer` | Manager-facing text. A new or revised proposal includes the confirmation question in the proposal language. |
| `memory_action` | `none`, `propose`, `approve`, `reject`, `edit`, `ambiguous`, `discard`. |
| `proposal` | Null, or canonical location, category, subject, full subject text, language, rationale. |

The server treats the object as untrusted. It ignores unknown actions. It ignores decision actions when this session has no `pending` row. It ignores `propose` while a `pending` row exists.

The letters "yes" or "sí" are not approval. Approval is `memory_action = approve` after the checks below.

## Session rules

`session_id` must match `[A-Za-z0-9_-]{1,64}`, the rule already on `POST /agent/query`. Missing or invalid means the memory section does not run. The answer path is unchanged.

The server does not mint session ids. Two callers who send the same id share one conversation, including its pending proposal. That is a collision, not proof they are the same person. This milestone does not add login to separate them.

Decision updates use `proposal_id` and `session_id` together. A pending row for another session is not readable and not updatable through the id. A miss is `memory_action` ignored, not an error that confirms the id exists.

A `pending` row with `pending_until` in the past is expired. That is a 7-day lifecycle rule. The touch discards it with `pending_expired` and writes no memory. A later approve of that same proposal id does nothing to `memories`, because the row is no longer `pending`. After a proposal is approved, rejected, edited, or discarded, the same `session_id` may open a new proposal. The closed id cannot be approved.

## Proposal creation

`propose` is accepted only when all of these hold:

- `session_id` is valid and the session has no `pending` proposal.
- The current message resolves to exactly one of the 14 restaurants.
- The subject slug is valid, and the text is the full fact for that subject only.
- The category is allowlisted and `language` is `en` or `es`.
- The text passes output guards and the eligibility screen.
- The manager stated the correction in this message. Speculation and hearsay are `none`.

The insert sets `pending` and writes `proposal_created`. The HTTP body includes `memory_proposal`.

Briefing wording that does not name one restaurant does not insert:

| Manager wording | Result |
| --- | --- |
| Medellín vegetable supplier, after dropping Zaragoza | City is ambiguous (four restaurants). Ask which one. No row. |
| Miami Beach weekend close | Unknown label. Ask for a canonical restaurant. No row. |
| Location 7 power outage | Unknown label. No row. No `loc_*` id is created. |
| El Poblado vegetable supplier delivers Wednesday | Resolves to Brasaland El Poblado, subject `vegetable-supplier`. Proposal allowed. |

## Authorization

```mermaid
stateDiagram-v2
  [*] --> Pending: propose
  Pending --> Approved: approve
  Pending --> Rejected: reject
  Pending --> Edited: edit
  Edited --> Pending: revised proposal
  Pending --> Pending: ambiguous
  Pending --> Discarded: discard or pending_expired
```

| State | Record | Ordinary retrieval |
| --- | --- | --- |
| Pending | `proposals.status = pending` | Excluded |
| Approved | Proposal `approved`. Subject row `active`. | Included when not expired |
| Rejected | Proposal `rejected`. No memory row. | Excluded |
| Edited | Old proposal `edited`. New proposal `pending`. | Excluded |
| Ambiguous | Decision `ambiguous`. Proposal stays `pending`. | Excluded |
| Discarded | Proposal `discarded`. | Excluded |

### Approval

The transaction locks the pending row for this session, re-checks eligibility, inserts the decision with `actor_id` null and `actor_type = unauthenticated_session`, then:

- inserts the new `memories` row as `active` for that subject, or
- marks only that subject's previous active row `superseded` and inserts the new version.

Meat-supplier and weekday-closing rows are not in the update. A second approve of an already approved proposal writes `duplicate_noop` and returns the existing `memory_id`.

The new memory row is `verification_status = unverified`. `verification_ref` may store a cited incident id or other source as provenance. Seeing that id in a tool result does not set `source_supported` or `verified`, and it does not establish the incident's reported cause. The answer says the manager approved the memory. It does not call the fact verified or company policy. A proposal whose `pending_until` has passed is not locked for approval. The transaction discards it and writes no memory.

### Rejection, edit, ambiguity, subject change

`reject` stores no memory. The proposal text remains only because it already passed eligibility.

`edit` requires a revised full text for the same subject. Eligibility runs again. The old proposal becomes `edited`. The new `pending` proposal points at it. A prohibited revision is not stored. The old proposal stays `pending`.

`ambiguous` records the decision and leaves the proposal `pending`. The answer asks for approve, reject, or edit.

`discard` closes the proposal when the manager changes subject without a decision. The same request may then answer the new question and, after the discard commits, open one new proposal. The partial unique index is the backstop.

## Consolidation

Consolidation runs inside the approval transaction for one `(location_key, category, subject_key)`. It does not scan other subjects.

| Situation | Result |
| --- | --- |
| No active row for the subject | `created`. |
| Active row, approved text differs | That row `superseded`. New row `active`. `superseded`. |
| Active row, text matches after trim | `noop` and `duplicate_noop`. |
| Two active rows for the same subject | Unique index. Transaction rolls back. |

Sibling subjects stay active. Rejected and pending proposals are never the source of an active row.

## Retrieval and conflicts

`MemoryStore.retrieve(location, category=…, subject=…)` applies the active, unexpired predicate. Answer-path loading currently retrieves all active subjects for the resolved restaurant; category/subject filters remain available on the store. Other restaurants are not loaded. No resolved restaurant means no restaurant-specific load.

| Match | What the answer may say |
| --- | --- |
| One subject | That fact, labeled as manager-approved memory when `unverified`. A source reference may be named as provenance. It is not called verified. |
| Several subjects in the category | Each subject separately. A vegetable day is not stated as the meat day. |
| Named subject with no row | No approved fact for that subject. A sibling subject is not substituted. |
| Two active rows for one subject | The record conflicts. Neither text is stated as the fact. The unique index makes this a storage failure, not a normal read. |

Loaded facts use the existing untrusted-source boundary. They are not appended to `MANAGER_SYSTEM`.

A pending proposal is mentioned only in its own session, as waiting for a decision. It is not stated as the operational fact. Other sessions do not receive it.

## Review

`review_due_at` on hours and suppliers does not change `status`. Expiry happens only when an approved action sets `expires_at` and `status = expired`. Ordinary retrieval then stops returning the row. The row stays for audit.
