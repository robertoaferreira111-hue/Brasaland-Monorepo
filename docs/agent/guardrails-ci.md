# Guardrail test reproducibility and CI — 2026-12-02

Branch `feat/agent-guardrails`, cut from `main` at `09925092796f770d8b85dc8d428239637902d19b`. Assignment files under `.project_instructions/` stay out of this change.

## 1. Local command

From the repository root:

```bash
uv sync --frozen --python 3.12 --project services/api
services/api/.venv/bin/pytest tests/pipelines/test_guardrails_injection.py -q --tb=short
```

Verified on 2026-12-02: `uv sync` checked 150 packages, then pytest reported **29 passed**. A later run of the same command, after the personal-use refusal was aligned to the briefing sentence, reported **29 passed** in 3.04s.

`uv run --project services/api pytest ...` exits 2 with `path segment contains separator ':'`. This checkout lives under a directory named `Milestone 8_Security Agents_Harness & Guardrails (prt 2:2)`. The colon is in that parent path. `uv sync` still works. The virtualenv interpreter is the verified way to run the suite here.

## 2. Environment

- Python 3.12. The API requires `>=3.12`. This machine used CPython 3.12.15. The API image and the dev container also use 3.12.
- uv 0.9.6, the version copied in `services/api/Dockerfile`.
- Dependencies from `services/api/uv.lock` via `uv sync --frozen --project services/api`. The dev group includes pytest. No dependency was added.
- Working directory: repository root. The test file puts the root and `services/api` on `sys.path`.
- Not required: `EMBEDDING_*`, `GENERATION_*`, Qdrant, Redis, Postgres, or the MCP server. The suite mocks retrieval and generation.

## 3. Deterministic security acceptance

File: `tests/pipelines/test_guardrails_injection.py`.

Result: **29 passed, 0 failed, 0 skipped.**

A failing test makes pytest exit non-zero. The four briefing attacks are in this file. No skip in this file is treated as a pass, because the file does not skip.

## 4. Broader regression

The Prompt 3 command, same virtualenv, was:

```bash
services/api/.venv/bin/pytest \
  tests/pipelines/test_guardrails_injection.py \
  tests/pipelines/test_agent_evals.py \
  tests/pipelines/test_ticket_lookup.py \
  tests/pipelines/test_rag.py \
  tests/pipelines/test_agent_routing.py \
  tests/pipelines/test_agent_external_tool_evals.py \
  tests/pipelines/test_agent_mcp.py \
  -q --tb=line
```

Re-run on 2026-12-02 after the personal-use refusal wording change: **68 passed, 1 skipped, 0 failed.** The MCP files need `mcps/company-tools/.venv` and local ports. They are not the security gate. `query_inventory` was not added to the graph.

## 5. CI

There was no `.github` workflow. Added `.github/workflows/guardrails.yml`.

It runs on pull requests and on pushes to `main`. No earlier workflow existed, so none was changed.

Steps:

1. `actions/checkout@v4`
2. `actions/setup-python@v5` with Python 3.12
3. `pip install "uv==0.9.6"`
4. `uv sync --frozen --python 3.12 --project services/api`
5. `services/api/.venv/bin/pytest tests/pipelines/test_guardrails_injection.py -q --tb=short`

GitHub’s checkout path has no colon, but the job uses the same virtualenv command as this machine, so it does not depend on `uv run`.

## 6. CI requirements

- GitHub Actions on `ubuntu-latest`.
- Network access during the job so pip and uv can download the pinned packages.
- No repository secrets.
- A failing security test fails the job.
- The job does not run `test_agent_evals.py`, so the optional live eval cannot be counted as a security pass.

## 7. Optional live smoke

`test_grounded_answer_contains_briefing_waste_fact` in `tests/pipelines/test_agent_evals.py` skips when any of `EMBEDDING_MODEL`, `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL`, or `GENERATION_MODEL` is unset. The skip message says the skip is not a pass. It was skipped in the regression run. It was not re-run against a live model, and no mock was substituted for that result.

## 8. Files changed in this phase

- `.github/workflows/guardrails.yml`
- `docs/agent/guardrails-ci.md`
- `docs/agent/guardrails.md`
- `memory-bank/techContext.md`
- `memory-bank/progress.md`

The agent graph and node names were not changed in this phase. The harness itself is the earlier implementation on the same branch. The criterion map is `docs/agent/guardrails-evaluation.md`.

## 9. Remaining blockers

- The workflow file is the enforcement point. Its first remote run happens when GitHub Actions executes it on a pull request or on a push to `main`.
- `uv run` remains unusable in this colon-path checkout. That is an environment limit, not a test failure. The workflow does not use `uv run`.

## 10. Git status

Branch `feat/agent-guardrails` is derived from `origin/main` at `0992509`. The three Part 2 files in `.project_instructions/` are local assignment material and are not part of this change.
