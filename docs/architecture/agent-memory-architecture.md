# Manager-support operational memory

The persistent store is on `feature/agent-memory` and is not on `main`. Before the existing `generate_answer` call, `query_node` loads active memories for one unambiguously resolved restaurant and the session-owned pending proposal into the untrusted user channel. When the request has a valid `session_id`, that same call may return a memory action. An eligible candidate is stored as `pending`. A later turn in that session may approve, reject, edit, leave ambiguous, or discard that row. Approve is the only conversational path that writes an active memory. `MANAGER_SYSTEM` is unchanged. Tool-only turns do not call the model.

Verified base: `3ee33144e6616beb136b4006890292cbdf4ec050`. Branch: `feature/agent-memory`.

Postgres schema `agent_memory` is the only operational memory store. Redis remains the Celery broker. Qdrant collection `brasaland_knowledge` remains the four company manuals. TinyDB remains suppliers and incidents. There is no second memory backend and no semantic index of facts.

## What stays

| Piece | Role |
| --- | --- |
| `services/agent/graph.py` | The only graph. `MemorySaver` checkpoints one trace. It is not operational memory. |
| `POST /agent/query` | The only agent HTTP entry. |
| `services/agent/routing.py` | Still chooses `rag`, `tool`, or `both` with no model call. |
| `services/agent/mcp_incidents.py` | Still calls only `manage_incident_ticket`. |
| `MANAGER_SYSTEM` | The agent system prompt. Prompt 2 may add memory rules to that same prompt. |
| `services/agent/harness/` | Screens input and output before any memory write. |
| `data/pipelines/rag.py` `retrieve()` | Searches only `brasaland_knowledge`. |

Each request still gets a new trace id. Approved facts are loaded by an explicit Postgres read for that run, then dropped with the run.

## Identity

An active fact is one location, one category, and one operational subject.

| Location | Category | Subject | What coexists |
| --- | --- | --- | --- |
| Brasaland El Poblado | `suppliers` | vegetable supplier | A meat-supplier row for the same restaurant |
| Brasaland El Poblado | `suppliers` | meat supplier | Not replaced by the vegetable row |
| Brasaland El Poblado | `hours` | weekday closing | A weekend-closing row for the same restaurant |
| Brasaland El Poblado | `hours` | weekend closing | Not replaced by the weekday row |

`subject_key` is the stable id. The server builds it from the subject label: Unicode case-fold, strip accents, turn punctuation into single hyphens. `Vegetable supplier` and `vegetable supplier` are `vegetable-supplier`. The stored key does not change when a later correction is approved. The new row supersedes the old row and copies `subject_key`. A Spanish wording updates `fact_text` and `subject_display`. It does not mint a second key when the model returns the existing `subject_key`.

A new label that slugifies to a different key is a different fact. `veg-supplier` does not merge into `vegetable-supplier`. The server does not guess that they are the same subject.

Categories: `hours`, `suppliers`, `known_incidents`, `procedure_exceptions`, `communication_preferences`.

## Locations

The canonical restaurants are the 14 names in root `CONTEXT.md`, also listed in `uis/website/lib/brasaPoints.ts`:

| City | Canonical labels |
| --- | --- |
| Medellín | Brasaland El Poblado, Brasaland Laureles, Brasaland Envigado, Brasaland Sabaneta |
| Bogotá | Brasaland Usaquén, Brasaland Chapinero, Brasaland Zona Rosa |
| Cali | Brasaland Granada, Brasaland Ciudad Jardín, Brasaland Unicentro |
| Miami | Brasaland Brickell, Brasaland Coral Gables |
| Orlando | Brasaland Downtown, Brasaland International Drive |

`location_key` stores that canonical label. Matching strips a leading "Brasaland", case-folds, and strips accents, so `el poblado` resolves to Brasaland El Poblado. The site token must be unique in the list. City names are not locations. `Medellín`, `Miami`, and `Bogotá` match four, two, and three restaurants. Those turns ask which restaurant and create no proposal.

`Miami Beach`, `location 7`, and `Zaragoza` are not in the list and are not aliases. No proposal is created, and no telemetry id is invented. `data/dev/inventory_seed.py` uses `loc_co_01` style ids and states they are not a registry. Memory does not use them.

A location is taken from the manager's current message. It is not inferred from an earlier turn, a retrieved manual, or a tool payload.

## One generation call

`query_node` already calls `rag.generate_answer` once. That call returns the answer and the memory action. There is no second model and no second agent.

`synthesize_answer` on a tool-only route formats the incident text and does not call the model. Those turns do not self-evaluate and do not write memory. A resolved-incident correction can be proposed only when the turn reaches `query_node`.

| Turn | Model call | Self-evaluation | Proposal |
| --- | --- | --- | --- |
| Guardrail block or redirect | No | No | No |
| Tool-only incident status or list | No | No | No |
| `query_node` (`rag`, or `both` after retrieval) | The existing one | Yes | Only if the subject is eligible and the restaurant resolves |
| Missing or invalid `session_id` | Unchanged | The call may run | No proposal and no decision |

Ordinary tool responses and tests that only mock `manage_incident_ticket` do not count as self-evaluation coverage.

## Lifecycle

1. Load active, unexpired facts for the resolved restaurant and the categories the question names. Do not load other restaurants.
2. The generation call returns `memory_action`.
3. The server checks eligibility, location, subject, and session. Prohibited text is dropped and not written.
4. A valid proposal becomes the single `pending` row for that `session_id`.
5. A later request with the same `session_id` classifies `approve`, `reject`, `edit`, `ambiguous`, or `discard`. Another session cannot act on that proposal id.
6. `approve` writes the new active row for that subject, marks the previous version `superseded`, and writes the audit row in one transaction.
7. Ordinary retrieval returns only `active` rows that are not expired.

Approval stores the fact as `unverified`. A cited incident id may be stored in `verification_ref` as provenance. That reference does not change the status and does not show that the incident's reported cause is true.

`source_supported` means one of the four company manuals states the stored fact. `verified` means the server ran `authoritative_manual_reconfirmation`: it re-read that manual and the fact was still present. Neither status is inferred from a reference existing. The answer calls an `unverified` row manager-approved memory. Only `verified` may be stated as an established operational fact. The graph does not call the transition.

## Review

Hours and suppliers get `review_due_at` 90 days after approval. That timestamp is not an expiry. The row stays `active` until a later approval supersedes it or an explicit expiry is approved. Known incidents, procedure exceptions, and communication preferences have no review timestamp. They end only by supersession or an approved expiry.

Seven days is a lifecycle rule, not a default to tune in code. `pending_until` is `created_at` plus 7 days. When that time has passed, the proposal is expired. An approve action against it does not write a memory. The next touch in that session sets `discarded` with reason `pending_expired`. A later message, including a clear approval, cannot approve that proposal id.

## Bilingual operation

Proposal language and the confirmation question follow the manager's message, English or Spanish. Stored `fact_text` stays in the approved language. Retrieval does not filter on language. The answering model phrases the reply in the question's language and does not replace the stored sentence.

## API

`answer` and `trace_id` stay. Optional `memory_proposal` is omitted when there is nothing to confirm. The object names the canonical location, the category, the subject, and the full text of that subject only.

## Prompt 2 sequence

1. Add the `agent_memory` migration. Do not apply it until asked.
2. Resolve the restaurant against the 14 labels before any insert.
3. Read and write by `(location_key, category, subject_key)` inside `query_node`'s existing generation call.
4. Enforce one pending proposal per `session_id`, session match on every decision, and the 7-day pending discard.
5. Add optional `memory_proposal`, omitted when null.
6. Test the briefing cases, location clarification, subject isolation, the 7-day expiry refusal, and the tool-only path as a non-evaluation. Do not set `source_supported` or `verified` from a source reference.

## Test design for the briefing

City-only and unknown labels ask for one of the 14 restaurants before any proposal row. The memorable content is what gets proposed after that clarification, on a turn that reaches `query_node`.

| Briefing example | Before a single restaurant is named | After one canonical restaurant is named |
| --- | --- | --- |
| Medellín vegetable supplier delivers Wednesday, not Tuesday. Zaragoza is dropped. | No proposal. Medellín is four restaurants. | Proposal allowed: `suppliers`, subject vegetable supplier, `unverified`. |
| Miami Beach closes at 11pm on weekends. | No proposal. Miami Beach is not in the list. | Proposal allowed only for the restaurant the manager then names. |
| Location 7 zero-sales alerts were a power outage, twice this month. | No proposal. `location 7` is not a label. | Proposal allowed for the named restaurant: `known_incidents`, `unverified`, even if an incident id is cited. |
| Yesterday's average ticket in Bogotá. | No proposal. | Still no proposal. One-off metric. |
| Thanks, that answers my question. | No proposal. | Still no proposal. |
| Translate this into English for Ashley's report. | No proposal. | Still no proposal. |

A test that only sees an incident id in a tool result and expects `verified` or `source_supported` fails the design. Expiry tests send an approval after `pending_until` and expect no active row.
