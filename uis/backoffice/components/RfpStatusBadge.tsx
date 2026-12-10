"use client";

import {
  displayStateLabel,
  ticketDisplayState,
  type RfpDisplayState,
} from "@/lib/rfpDisplay";

const CLASS_BY_STATE: Record<RfpDisplayState, string> = {
  analyzing: "badge-rfp-analyzing",
  intake_complete: "badge-rfp-complete",
  discarded: "badge-rfp-discarded",
  failed: "badge-rfp-failed",
  stalled: "badge-rfp-stalled",
  drafting: "badge-rfp-analyzing",
  under_evaluation: "badge-rfp-analyzing",
  needs_human_review: "badge-rfp-stalled",
  waiting_for_approval: "badge-rfp-waiting",
  done: "badge-rfp-done",
};

export default function RfpStatusBadge({
  status,
  pipeline_error,
  stalled,
}: {
  status: string;
  pipeline_error: string | null;
  stalled: boolean;
}) {
  const state = ticketDisplayState({ status, pipeline_error, stalled });
  const label = displayStateLabel(state);
  return (
    <span className={`badge ${CLASS_BY_STATE[state]}`}>
      <span className="sr-only">Status: </span>
      {label}
      {state === "failed" && (
        <span className="sr-only"> — processing failed</span>
      )}
      {state === "stalled" && (
        <span className="sr-only"> — processing appears stuck</span>
      )}
    </span>
  );
}
