# Part 2 submission evidence

Durable copies of live EvaluationResult examples and Phase 4b iteration stats for PR review.
Local `/tmp` artifacts are not required to grade this branch.

## Passing section (live)

Source run: Phase 4 natural `brasaland-request-1.pdf`, department `operaciones`.

```json
{
  "final": true,
  "attempts": [
    {
      "round": 1,
      "rule_ids": [],
      "overall_pass": true,
      "relevance_pass": true,
      "compliance_pass": true,
      "missing_aspects": [],
      "readability_pass": true
    }
  ],
  "relevance": {
    "pass": true,
    "findings": [
      "The proposal deadline, September 2, 2026, is omitted from the draft."
    ],
    "missing_aspects": [],
    "unsupported_claims": []
  },
  "compliance": {
    "pass": true,
    "rule_ids": [],
    "violations": []
  },
  "iterations": 0,
  "readability": {
    "pass": true,
    "score": 13.0,
    "details": {
      "reason": null,
      "computable": true,
      "word_count": 160,
      "over_threshold": [],
      "max_gunning_fog": 17.0,
      "missing_metrics": [],
      "gunning_fog_score": 15.570548862115126,
      "flesch_kincaid_grade": 13.0,
      "max_flesch_kincaid_grade": 14.0
    }
  },
  "overall_pass": true,
  "department_id": "operaciones",
  "needs_human_review": false,
  "infrastructure_error": null,
  "feedback_for_generator": "Note (non-failing): The proposal deadline, September 2, 2026, is omitted from the draft."
}
```

## Failing section (live)

Source run: Phase 4b fixture re-check `setup_under_ten` (`compliance.pass == false`, rule id `GUIDELINE_MIN_SETUP_BUSINESS_DAYS`).

```json
{
  "department_id": "operaciones",
  "readability": {
    "pass": true,
    "score": null,
    "details": {
      "computable": false,
      "reason": "text_too_short",
      "word_count": 35,
      "non_failing": true
    }
  },
  "relevance": {
    "pass": true,
    "missing_aspects": [],
    "unsupported_claims": [],
    "findings": [
      "The stated setup time of 5 business days is below the required floor of at least 10 business days."
    ]
  },
  "compliance": {
    "pass": false,
    "rule_ids": [
      "GUIDELINE_MIN_SETUP_BUSINESS_DAYS",
      "GUIDELINE_UNSOURCED_FIGURES"
    ],
    "violations": [
      "Setup or delivery promised in fewer than 10 business days: Setup will be complete in 5 business days.",
      "Unsourced figures: 5 (draft)"
    ]
  },
  "overall_pass": false,
  "feedback_for_generator": "Revise the previous draft in place. Preserve content that already passes; fix only the failures below.\nNote (non-failing): The stated setup time of 5 business days is below the required floor of at least 10 business days.\nGUIDELINE_MIN_SETUP_BUSINESS_DAYS: Setup or delivery promised in fewer than 10 business days: Setup will be complete in 5 business days.\nGUIDELINE_UNSOURCED_FIGURES: Unsourced figures: 5 (draft)",
  "iterations": 0,
  "final": false,
  "needs_human_review": false,
  "infrastructure_error": null,
  "attempts": []
}
```

## Phase 4b natural loop stats

Database: `brasaland_rfp_phase4b_live` (left in place; not deleted).

- 3× request-1 (FX 4000) + 3× request-2 (FX unset)
- 0 natural exhaustions across 21 section outcomes
- Average iterations ≈ 0.57; first-pass 9/21

```json
{
  "brasaland-request-1.pdf": {
    "runs": 3,
    "sections": {
      "marketing": {
        "first_pass": 2,
        "exhausted": 0,
        "iters": [
          0,
          1,
          0
        ],
        "n": 3
      },
      "operaciones": {
        "first_pass": 3,
        "exhausted": 0,
        "iters": [
          0,
          0,
          0
        ],
        "n": 3
      },
      "procurement": {
        "first_pass": 0,
        "exhausted": 0,
        "iters": [
          1,
          1,
          1
        ],
        "n": 3
      },
      "training": {
        "first_pass": 1,
        "exhausted": 0,
        "iters": [
          1,
          1,
          0
        ],
        "n": 3
      }
    }
  },
  "brasaland-request-2.pdf": {
    "runs": 3,
    "sections": {
      "procurement": {
        "first_pass": 0,
        "exhausted": 0,
        "iters": [
          1,
          1,
          1
        ],
        "n": 3
      },
      "marketing": {
        "first_pass": 0,
        "exhausted": 0,
        "iters": [
          1,
          1,
          1
        ],
        "n": 3
      },
      "operaciones": {
        "first_pass": 3,
        "exhausted": 0,
        "iters": [
          0,
          0,
          0
        ],
        "n": 3
      }
    }
  }
}
```

## Forced exhaustion

FK/fog thresholds 0.1, `RFP_RESPONSE_MAX_ITERATIONS=2`. Ticket status `needs_human_review`; capped sections remain in the handoff.

```json
{
  "ticket_id": "8699482d-49ab-4abb-ae89-c6c28d9d3e50",
  "status": "needs_human_review",
  "response_seconds": 48.2,
  "section_outcomes": [
    {
      "department_id": "marketing",
      "ok": true,
      "exhausted": false,
      "iterations": 0,
      "overall_pass": true
    },
    {
      "department_id": "operaciones",
      "ok": false,
      "exhausted": true,
      "iterations": 2,
      "overall_pass": false
    },
    {
      "department_id": "procurement",
      "ok": false,
      "exhausted": true,
      "iterations": 2,
      "overall_pass": false
    },
    {
      "department_id": "training",
      "ok": false,
      "exhausted": true,
      "iterations": 2,
      "overall_pass": false
    }
  ],
  "average_iterations": 1.5,
  "part2_progress": {
    "state": "needs_review",
    "average_iterations": 1.5,
    "sections_final": 4,
    "sections_total": 4
  }
}
```

## Required unit tests

| Requirement | Test |
| --- | --- |
| Generator success | `tests/pipelines/test_rfp_response_drafts.py::test_each_department_generator_succeeds_with_its_own_focus`, `tests/pipelines/test_rfp_response_loop.py::test_first_pass_success`, `tests/pipelines/test_rfp_generator.py` |
| Evaluator fail path | `tests/pipelines/test_rfp_evaluator.py::test_relevance_fail_path_with_mocked_llm`, `tests/pipelines/test_rfp_response_loop.py::test_fail_then_regenerate_with_feedback` |
| Anchored BRIEFING compliance fail | `tests/pipelines/test_rfp_evaluator.py::test_setup_under_ten_business_days_is_anchored_briefing_fail`, `tests/pipelines/test_rfp_evaluator.py::test_combiner_overall_pass_and_feedback` |
| Guidelines fail names rule id + regenerates | `tests/pipelines/test_rfp_response_loop.py::test_guidelines_failure_feedback_names_rule_and_regenerates` |
