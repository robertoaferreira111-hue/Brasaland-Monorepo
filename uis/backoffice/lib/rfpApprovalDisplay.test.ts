import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  approvalProgressLabel,
  hasCeoRejection,
  hasSectionRejection,
  outcomeLabel,
  readinessItem,
  renderMarkdownLite,
} from "./rfpApprovalDisplay.ts";

describe("approvalProgressLabel", () => {
  it("counts approved departments", () => {
    assert.equal(
      approvalProgressLabel({
        departments: [
          { department_id: "marketing", approval_status: "approved" },
          { department_id: "operaciones", approval_status: "pending" },
        ],
      }),
      "1 of 2 departments approved",
    );
  });
});

describe("blocked indicators", () => {
  it("detects CEO and section rejection reasons", () => {
    assert.equal(hasCeoRejection({ reasons: ["ceo_rejected"] }), true);
    assert.equal(
      hasSectionRejection({ reasons: ["section_rejected:marketing"] }),
      true,
    );
  });
});

describe("readinessItem", () => {
  it("explains known reason codes", () => {
    assert.match(readinessItem("ceo_pending").label, /CEO approval/i);
    assert.match(
      readinessItem("department_not_approved:marketing").clears,
      /marketing owner/i,
    );
  });
});

describe("outcomeLabel", () => {
  it("labels not_evaluable so it is not a pass", () => {
    assert.match(outcomeLabel("not_evaluable"), /not a pass/i);
  });
});

describe("renderMarkdownLite", () => {
  it("renders headings and bold without inventing text", () => {
    const html = renderMarkdownLite("# Title\n\n**bold** line");
    assert.match(html, /<h1>Title<\/h1>/);
    assert.match(html, /<strong>bold<\/strong>/);
  });
});
