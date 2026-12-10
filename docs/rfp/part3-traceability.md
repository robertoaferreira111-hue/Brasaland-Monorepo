# Part 3 traceability matrix

Maps the Part 3 assignment (“What you need to do”, “Testing”, “What we will
evaluate”) and BRIEFING §2.1 / §5 / §6 / §7 to concrete repository evidence.

## What you need to do

| Requirement | Evidence |
| --- | --- |
| Human approval interrupt per department | `data/pipelines/rfp_approval/graph.py` (`present` + `interrupt`); `tests/pipelines/test_rfp_approval_gate.py::test_start_interrupts_with_the_stored_evaluation` |
| Parallel departments (one pause does not block others) | `tests/pipelines/test_rfp_approval_gate.py::test_departments_pause_independently`; `tests/pipelines/test_rfp_approval_e2e.py` (trace proof) |
| Persist / resume from checkpoint | `data/pipelines/rfp_approval/checkpointer.py`; `test_paused_department_resumes_from_a_new_process`; `test_checkpoint_survives_restart_and_isolates_threads` |
| Max iteration / change-round guard | `config.DEFAULT_MAX_CHANGE_ROUNDS`; `test_request_changes_regenerates_then_stops_at_the_limit` |
| Arbitration with fixed arbiters (not LLM consensus) | `arbitration.py`, `coordinator.py`, `config.ARBITRATION_TRIGGERS`; `test_rfp_approval_coordinator.py`; `test_rfp_approval_trigger_simulation.py` |
| Statuses `waiting_for_approval` / `done` | `Ticket.set_part3_status`; completion tests; continuity audit |
| Trace per node (actor, summaries, timestamps) | `trace.py`; `test_trace_covers_a_change_request_and_an_approval` |
| Final document after all approvals (+ CEO) | `synthesize.py`; `test_rfp_approval_completion.py`; E2E stub |
| Backoffice actions for owners / CEO / readers | `uis/backoffice/components/RfpApprovalPanel.tsx`; `services/rfp.ts` |
| Proposal vs internal review record | `FinalDocument.review_markdown`; Prompt 5b completion tests |

## Testing (assignment unit / integration list)

| Required test | File |
| --- | --- |
| Successful interruption and resume | `test_rfp_approval_gate.py` (`test_start_interrupts…`, `test_paused_department_resumes…`) |
| Iteration / change-request limit reached | `test_request_changes_regenerates_then_stops_at_the_limit` |
| Arbitration on disagreement | `test_forced_changes_on_an_interrupted_section`, `test_simulation_cost_vs_feasibility…` |
| Parallel-approval trace assertion | `test_rfp_approval_e2e.py::test_stubbed_part3_path_to_done_with_parallel_trace_and_ceo` |
| Stubbed full Part 3 path (CI) | `test_rfp_approval_e2e.py` |
| Live seed script (Parts 1–3) | `scripts/rfp_part3_e2e_live.py` |
| Trigger simulations | `test_rfp_approval_trigger_simulation.py` |
| Continuity audit | `test_rfp_continuity_audit.py` |
| Regeneration failure visible | `test_rfp_approval_regeneration_failure.py` |

## What we will evaluate

| Criterion | Where shown |
| --- | --- |
| Parallel HITL with independent resumes | Gate + E2E tests; approval UI cards |
| Deterministic arbitration + CEO gate | Coordinator + trigger simulation tests; README trigger table |
| Traceability of decisions | `ticket_trace` API + UI execution trace |
| Final proposal + internal review | Completion tests; live script hashes; UI panels |
| Continuity Parts 1→2→3 | `test_rfp_continuity_audit.py` |
| Reproducible demo | Stubbed E2E + live script usage in approval README |

## Design questions (short answers)

1. **Rejection.** A department `reject` is terminal for that section and blocks
   synthesis (`conflict` / readiness). A CEO `reject` is terminal for the ticket
   gate. Forced arbitration never overwrites a human reject.
2. **Minimum human info for confidence.** Owners see the stored draft,
   evaluation payload (including `needs_human_review`), change-round / limit
   flags, and decision history before acting. Annual value source (parsed /
   manual / unknown) is shown explicitly.
3. **Why triggers are deterministic.** BRIEFING §7 requires fixed arbiters and
   structured contradictions. The arbitration node evaluates facts and config
   only; it never asks an LLM to negotiate.

## Gaps closed in this delivery

- Dedicated stubbed E2E with parallel-trace + CEO + final document.
- Labeled trigger simulations for all three BRIEFING ids.
- Continuity audit for status clocks and draft preservation.
- Live script from seed PDFs through `done`.
- Approval package README + this matrix.
- CI includes `test_rfp_approval_api.py`.
