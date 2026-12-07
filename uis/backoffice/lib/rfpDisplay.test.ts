/**
 * Display-mapping checks for RFP UI.
 *
 * The backoffice package.json has no test runner (no Jest/Vitest). These
 * assertions run with Node's built-in test runner after TypeScript strip:
 *   node --experimental-strip-types --test lib/rfpDisplay.test.ts
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  displayValue,
  isTerminalTicket,
  listRowMarkers,
  NOT_STATED,
  rfpDetailSections,
  ticketDisplayState,
} from "./rfpDisplay.ts"; // node --experimental-strip-types requires the suffix

describe("ticketDisplayState", () => {
  it("maps intake_complete", () => {
    assert.equal(
      ticketDisplayState({
        status: "intake_complete",
        pipeline_error: null,
        stalled: false,
      }),
      "intake_complete",
    );
  });

  it("maps discarded", () => {
    assert.equal(
      ticketDisplayState({
        status: "discarded",
        pipeline_error: null,
        stalled: false,
      }),
      "discarded",
    );
  });

  it("maps failed from pipeline_error while analyzing", () => {
    assert.equal(
      ticketDisplayState({
        status: "analyzing",
        pipeline_error: "department workers failed [operaciones]",
        stalled: false,
      }),
      "failed",
    );
  });

  it("maps stalled only when analyzing with no error", () => {
    assert.equal(
      ticketDisplayState({
        status: "analyzing",
        pipeline_error: null,
        stalled: true,
      }),
      "stalled",
    );
  });

  it("maps analyzing in progress", () => {
    assert.equal(
      ticketDisplayState({
        status: "analyzing",
        pipeline_error: null,
        stalled: false,
      }),
      "analyzing",
    );
  });
});

describe("isTerminalTicket", () => {
  it("stops polling on complete, discarded, or recorded error", () => {
    assert.equal(
      isTerminalTicket({ status: "intake_complete", pipeline_error: null }),
      true,
    );
    assert.equal(
      isTerminalTicket({ status: "discarded", pipeline_error: null }),
      true,
    );
    assert.equal(
      isTerminalTicket({
        status: "analyzing",
        pipeline_error: "boom",
      }),
      true,
    );
    assert.equal(
      isTerminalTicket({ status: "analyzing", pipeline_error: null }),
      false,
    );
  });
});

describe("displayValue", () => {
  it("shows not stated for empty API values", () => {
    assert.equal(displayValue(null), NOT_STATED);
    assert.equal(displayValue(""), NOT_STATED);
    assert.equal(displayValue("  "), NOT_STATED);
    assert.equal(displayValue("Sunset Bay"), "Sunset Bay");
  });
});

describe("rfpDetailSections", () => {
  it("shows progress for analyzing", () => {
    assert.deepEqual(
      rfpDetailSections({
        status: "analyzing",
        pipeline_error: null,
        stalled: false,
      }),
      ["progress"],
    );
  });

  it("shows stalled warning, not forever-working progress", () => {
    assert.deepEqual(
      rfpDetailSections({
        status: "analyzing",
        pipeline_error: null,
        stalled: true,
      }),
      ["stalled_warning"],
    );
  });

  it("shows pipeline failure when pipeline_error is present", () => {
    assert.deepEqual(
      rfpDetailSections({
        status: "analyzing",
        pipeline_error: "department workers failed [operaciones]",
        stalled: false,
      }),
      ["pipeline_failure"],
    );
  });

  it("shows discarded reason panel and no department analysis", () => {
    const sections = rfpDetailSections({
      status: "discarded",
      pipeline_error: null,
      stalled: false,
      metadata: { classifier_reason: "Job application, not an RFP" },
    });
    assert.deepEqual(sections, ["discarded", "metadata"]);
    assert.ok(!sections.includes("departments"));
  });

  it("shows summary, metadata, and departments for intake_complete", () => {
    assert.deepEqual(
      rfpDetailSections({
        status: "intake_complete",
        pipeline_error: null,
        stalled: false,
        metadata: { client_name: "Sunset Bay Hospitality" },
        synthesizer_payload: {
          contradictions: [{ field: "deadline", notes: "two dates" }],
        },
      }),
      ["metadata", "summary", "contradictions", "departments"],
    );
  });
});

describe("listRowMarkers", () => {
  it("marks failed and stalled rows in text, not color alone", () => {
    assert.deepEqual(
      listRowMarkers({ pipeline_error: "boom", stalled: false }),
      ["Failed"],
    );
    assert.deepEqual(
      listRowMarkers({ pipeline_error: null, stalled: true }),
      ["Stalled"],
    );
    assert.deepEqual(
      listRowMarkers({ pipeline_error: null, stalled: false }),
      [],
    );
  });
});
