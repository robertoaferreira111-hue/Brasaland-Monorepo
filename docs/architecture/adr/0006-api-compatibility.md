# ADR 0006 — API compatibility

- Status: accepted and implemented on `feature/agent-memory`
- Date: 2026-12-03

## Decision

`POST /agent/query` keeps `question` and optional `session_id`. The response keeps `answer` and `trace_id`. Prompt 2 adds one optional object, `memory_proposal`, and omits it when there is nothing to confirm.

## Current contract

`AgentQueryRequest` and `AgentQueryResponse` in `services/api/app/routers/agent.py` use `extra="forbid"`. The response fields today are `answer: str` and `trace_id: str`. Callers that only read those two fields remain correct if a new field is optional and absent by default.

`extra="forbid"` on the response model rejects unexpected fields on input to that model. It does not stop a declared optional field from being serialized. The route must exclude the field when it is null so a no-proposal response stays `{answer, trace_id}`.

## `memory_proposal` when present

| Field | Meaning |
| --- | --- |
| `proposal_id` | UUID. |
| `operation` | `create` or `supersede`. |
| `location` | Canonical restaurant label from `CONTEXT.md`. |
| `category` | Allowlisted category. |
| `subject` | Subject label. The server slug is not a second public id beyond `target_memory_id`. |
| `proposed_content` | Full text for that subject only. |
| `verification_status` | `unverified` on every proposal this milestone creates. `source_supported` and `verified` are not set from a source reference. |
| `language` | `en` or `es`. |
| `rationale` | Short reason. |
| `target_memory_id` | Present only for `supersede`. |

No confidence score is returned. The server does not treat model confidence as permission to skip approval.

## Behavior that stays

- A request with no memorable correction returns the same JSON shape as today.
- `GET /agent/sessions/{session_id}/guardrails` is unchanged.
- `POST /knowledge/query` is unchanged.
- Error mapping for empty questions, retrieval failure, and generation failure stays in `_failure_detail`.
- A memory-store outage on a normal answer does not change the HTTP status of a successful answer.

## Consequences

Prompt 2 changes `AgentQueryResponse` by one optional field and sets the route to exclude nulls. It does not rename `answer` or `trace_id`. It does not require `session_id`. Clients that reject unknown JSON properties will see `memory_proposal` only on turns that actually propose a memory; that is the compatibility limit, and it is accepted because the milestone requires the proposal in the same response as the answer.
