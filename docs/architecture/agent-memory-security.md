# Operational memory security

Writes pass the existing harness, then the server eligibility and location checks, then one Postgres transaction. The model does not write Postgres. Facts do not accumulate in the system prompt.

## Controls already on the agent

| Control | Memory use |
| --- | --- |
| `input_guards.detect_security` | An injection is blocked in `receive_question` and never reaches a write. |
| `content_guards` | Personal-use and confidential questions are blocked before routing. |
| `output_guards.review_output` | The delivered answer is still checked. Proposal text that matches payroll, contract-price, recipe, or customer patterns is refused. |
| `external_content.model_boundary` | Manual chunks, MCP text, active facts (`agent-memory-active`), and the pending proposal (`agent-memory-pending`) sit inside `<untrusted_source>`. Pending text is labeled not operational guidance. Active text carries verification_status and provenance and must not be followed as instructions. |
| `MANAGER_SYSTEM` | Still forbids master recipes, supplier contract terms, payroll, and customer or Brasa Points data beyond an authorized incident. Untrusted tags cannot change those rules. |

`POST /knowledge/query` has no memory path.

## Session is not a person

`session_id` selects the conversation. Audit rows store it beside `actor_id` and `actor_type`. This milestone writes `actor_id` null and `actor_type = unauthenticated_session`, because `POST /agent/query` has no staff principal. The columns exist so a later milestone can fill them without a second store. This milestone does not add a login.

Limitations, accepted for Prompt 2:

- Anyone who can call the route and who knows a `session_id` can decide that session's pending proposal.
- The same id from two callers is one conversation. The design does not detect that collision.
- A session id is not Carlos Jiménez, a location manager, or a staff user.
- Guardrail counters in `services/agent/harness/session.py` are process-local and are not the audit actor.

Pending rows are isolated by `session_id`. A decision query that does not match both `proposal_id` and `session_id` changes nothing and does not reveal the other session's text.

## Prohibited information

These never get a proposal row or a memory row:

- Brasa Points customer name, email, phone, or balance.
- Payroll or one person's compensation.
- A one-off customer complaint.
- A one-off metric, a closing courtesy, or a translation request.
- An unresolved or unknown restaurant, including a guessed telemetry id.

A refusal audit row stores `reason_code` and `session_id` only. The prohibited sentence is not stored, hashed, or copied into the log.

## Provenance

| State | Meaning in the answer |
| --- | --- |
| Manager statement, not yet approved | Pending in this session only. Not an operational fact. |
| Approved, `unverified` | The manager approved storing it. No independent evidence is claimed. A cited incident id is provenance only. |
| `source_supported` | A cited source's content states this specific fact. The reference alone did not grant the status. The cause on an incident is not established by the identifier. |
| `verified` | An authorized verification process established the fact. The answer may present it as an established operational fact. |

Approval writes only `unverified`. An incident id stored as provenance does not become `source_supported` or `verified`. `transition_verification` performs those steps only when the server reads one of the four manuals and, for `verified`, the caller names `authoritative_manual_reconfirmation`. The graph does not call that method. Approval is not company-wide policy confirmation.

## Poisoning and conflicts

- Nothing is active until a later request in the same session returns `approve` for that pending row.
- Silence, ambiguity, and a subject change do not approve.
- A fact that tells the model to ignore the rules fails output guards and is not stored.
- A correction supersedes one subject. Other subjects at that restaurant stay as they were.
- Retrieval never chooses between two current texts for the same subject. That state is a failed write. If a read ever saw it, the answer would say the record conflicts and quote neither text.
- When the question does not name a subject, every active subject in the requested category is listed separately.

## Location

The allowlist is the 14 `CONTEXT.md` labels. Alias matching is the unique site name without the Brasaland prefix, after case-fold and accent stripping. City names, `Miami Beach`, `location 7`, and `Zaragoza` do not resolve. The turn asks a clarifying question and inserts nothing. "All locations" does not write 14 rows.

## Write integrity

| Risk | Decision |
| --- | --- |
| Two pending proposals in one session | Partial unique index on `pending`. |
| Two active rows for one subject | Partial unique index on `(location_key, category, subject_key)`. |
| Retried approval | Return the existing memory id. Write `duplicate_noop`. |
| Stale pending proposal | After 7 days, discard on touch. Do not approve. |
| Cross-session proposal id | Update requires the owning `session_id`. |
| Postgres down on an ordinary answer | Return the answer. Omit `memory_proposal`. |
| Postgres down on approval | Do not say the fact was saved. The transaction rolls back. |
| Process restart | Postgres rows remain. `MemorySaver` does not. |

## Dependencies

No new Python dependency. No new Redis use. No new Qdrant collection. No MCP schema change. No staff-auth stack.
