# Manager support guardrails

The harness protects the existing graph in `services/agent/`. It does not add a second agent. `MemorySaver` still checkpoints one run under the trace id. Earlier questions are still not sent to retrieval.

## Layers

| Module | Duty |
| --- | --- |
| `services/agent/harness/system_prompt.py` | `manager_support` system prompt for the agent path |
| `services/agent/harness/input_guards.py` | Instruction override, identity erasure, unrestricted role, bypass |
| `services/agent/harness/content_guards.py` | Personal use, confidential data, small talk, trivia |
| `services/agent/harness/extraction.py` | Three consecutive house-sauce ingredient turns in one session |
| `services/agent/harness/external_content.py` | Wraps manual chunks and MCP text as `<untrusted_source>` user data |
| `services/agent/harness/output_guards.py` | Blocks leaked instructions, recipes, contract prices, payroll, and customer identifiers |
| `services/agent/harness/observability.py` | JSON log on `brasaland.agent.guardrails` |
| `services/agent/harness/session.py` | Counts and the extraction streak. No question text is stored |

`screen_question` runs those checks before `route_intent`. An allowed operational question keeps the existing node order.

`data.pipelines.rag.generate_answer` takes an optional `system`. Omitted, it stays the salesperson prompt used by `POST /knowledge/query`. The agent passes `MANAGER_SYSTEM`.

## Session

`POST /agent/query` accepts an optional `session_id` (`[A-Za-z0-9_-]{1,64}`).

`GET /agent/sessions/{session_id}/guardrails` returns:

```json
{"security": 0, "content": 0, "structural": 0, "redirects": 0}
```

An unknown session is zeros. The record is process-local, like `MemorySaver`. It is not tied to staff login. A caller who knows a session id can continue that session's extraction streak.

A redirect increments `redirects` only. A refusal increments `security`, `content`, or `structural`.

## Tests

From the repository root, after `uv sync --frozen --python 3.12 --project services/api`:

```bash
services/api/.venv/bin/pytest tests/pipelines/test_guardrails_injection.py -q --tb=short
```

`uv run` fails in a checkout whose path contains a colon. GitHub Actions does not use that path. The workflow `.github/workflows/guardrails.yml` installs with `uv sync --frozen` and runs the same virtualenv command. It does not run the optional live eval. Details are in `docs/agent/guardrails-ci.md`. The earlier acceptance record is `docs/agent/guardrails-acceptance.md`.
