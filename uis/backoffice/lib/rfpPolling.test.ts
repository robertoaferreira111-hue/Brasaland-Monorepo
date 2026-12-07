/**
 * Polling cadence and stop conditions. No React test runner in this package.
 *   node --experimental-strip-types --test lib/rfpPolling.test.ts
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  RFP_POLL_ACTIVE_MS,
  RFP_POLL_BACKOFF_MAX_MS,
  RFP_POLL_STALLED_MS,
  rfpPollBackoffMs,
  rfpPollIntervalMs,
  shouldPollTicket,
} from "./rfpPolling.ts";

describe("shouldPollTicket", () => {
  it("starts for analyzing without a recorded error", () => {
    assert.equal(
      shouldPollTicket({
        enabled: true,
        status: "analyzing",
        pipeline_error: null,
      }),
      true,
    );
  });

  it("stops on intake_complete, discarded, recorded error, disable, or missing ticket", () => {
    assert.equal(
      shouldPollTicket({
        enabled: true,
        status: "intake_complete",
        pipeline_error: null,
      }),
      false,
    );
    assert.equal(
      shouldPollTicket({
        enabled: true,
        status: "discarded",
        pipeline_error: null,
      }),
      false,
    );
    assert.equal(
      shouldPollTicket({
        enabled: true,
        status: "analyzing",
        pipeline_error: "department workers failed [training]",
      }),
      false,
    );
    assert.equal(
      shouldPollTicket({
        enabled: false,
        status: "analyzing",
        pipeline_error: null,
      }),
      false,
    );
    assert.equal(
      shouldPollTicket({
        enabled: true,
        status: null,
        pipeline_error: null,
      }),
      false,
    );
  });

  it("keeps polling stalled analyzing tickets (slower cadence is separate)", () => {
    assert.equal(
      shouldPollTicket({
        enabled: true,
        status: "analyzing",
        pipeline_error: null,
      }),
      true,
    );
  });

  it("does not poll Part 2 statuses", () => {
    for (const status of ["drafting", "under_evaluation", "needs_human_review"]) {
      assert.equal(
        shouldPollTicket({
          enabled: true,
          status,
          pipeline_error: null,
        }),
        false,
      );
    }
  });
});

describe("rfpPollIntervalMs", () => {
  it("uses a slower cadence for stalled tickets", () => {
    assert.equal(rfpPollIntervalMs(false), RFP_POLL_ACTIVE_MS);
    assert.equal(rfpPollIntervalMs(true), RFP_POLL_STALLED_MS);
    assert.ok(RFP_POLL_STALLED_MS > RFP_POLL_ACTIVE_MS);
  });
});

describe("rfpPollBackoffMs", () => {
  it("doubles then caps after failed requests", () => {
    assert.equal(rfpPollBackoffMs(1), 2000);
    assert.equal(rfpPollBackoffMs(2), 4000);
    assert.equal(rfpPollBackoffMs(3), 8000);
    assert.equal(rfpPollBackoffMs(10), RFP_POLL_BACKOFF_MAX_MS);
  });
});
