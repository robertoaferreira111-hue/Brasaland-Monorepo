import type { RfpTicketDetail, RfpTicketListItem } from "@/services/rfp";

export const NOT_STATED = "not stated";

export function displayValue(value: string | null | undefined): string {
  if (value == null) return NOT_STATED;
  const trimmed = value.trim();
  return trimmed ? trimmed : NOT_STATED;
}

export function displayList(values: string[] | null | undefined): string {
  if (!values || values.length === 0) return NOT_STATED;
  return values.join(", ");
}

export function shortTicketId(ticketId: string): string {
  return ticketId.slice(0, 8);
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return NOT_STATED;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

/** Display outcome derived only from API fields (no invented statuses). */
export type RfpDisplayState =
  | "analyzing"
  | "intake_complete"
  | "discarded"
  | "failed"
  | "stalled"
  | "drafting"
  | "under_evaluation"
  | "needs_human_review"
  | "waiting_for_approval"
  | "done";

export function ticketDisplayState(
  ticket: Pick<RfpTicketListItem | RfpTicketDetail, "status" | "pipeline_error" | "stalled">,
): RfpDisplayState {
  if (ticket.status === "done") return "done";
  if (ticket.status === "waiting_for_approval") return "waiting_for_approval";
  if (ticket.status === "needs_human_review") return "needs_human_review";
  if (ticket.status === "under_evaluation") return "under_evaluation";
  if (ticket.status === "drafting") return "drafting";
  if (ticket.status === "intake_complete") return "intake_complete";
  if (ticket.status === "discarded") return "discarded";
  if (ticket.pipeline_error) return "failed";
  if (ticket.stalled) return "stalled";
  return "analyzing";
}

export function displayStateLabel(state: RfpDisplayState): string {
  switch (state) {
    case "intake_complete":
      return "Intake complete";
    case "discarded":
      return "Discarded";
    case "failed":
      return "Failed";
    case "stalled":
      return "Stalled";
    case "drafting":
      return "Drafting";
    case "under_evaluation":
      return "Under evaluation";
    case "needs_human_review":
      return "Needs human review";
    case "waiting_for_approval":
      return "Waiting for approval";
    case "done":
      return "Done";
    default:
      return "Analyzing";
  }
}

export function isTerminalTicket(
  ticket: Pick<RfpTicketListItem | RfpTicketDetail, "status" | "pipeline_error">,
): boolean {
  return (
    ticket.status === "intake_complete" ||
    ticket.status === "discarded" ||
    ticket.status === "done" ||
    Boolean(ticket.pipeline_error)
  );
}

export function readabilitySummary(
  scores: Record<string, unknown> | null | undefined,
): string {
  if (!scores || Object.keys(scores).length === 0) return NOT_STATED;
  return Object.entries(scores)
    .map(([key, value]) => `${key}: ${String(value)}`)
    .join(" · ");
}

export type RfpDetailSection =
  | "progress"
  | "stalled_warning"
  | "pipeline_failure"
  | "discarded"
  | "metadata"
  | "summary"
  | "contradictions"
  | "departments";

/** Which Marketing-facing panels a ticket should show, from API fields only. */
export function rfpDetailSections(ticket: {
  status: string;
  pipeline_error: string | null;
  stalled: boolean;
  metadata?: unknown;
  synthesizer_payload?: { contradictions?: unknown[] } | null;
}): RfpDetailSection[] {
  const state = ticketDisplayState(ticket);
  const sections: RfpDetailSection[] = [];
  if (state === "analyzing") sections.push("progress");
  if (state === "stalled") sections.push("stalled_warning");
  if (state === "failed") sections.push("pipeline_failure");
  if (state === "discarded") sections.push("discarded");
  if (ticket.metadata || state === "intake_complete") sections.push("metadata");
  if (state === "intake_complete") {
    sections.push("summary");
    const contradictions = ticket.synthesizer_payload?.contradictions;
    if (Array.isArray(contradictions) && contradictions.length > 0) {
      sections.push("contradictions");
    }
    sections.push("departments");
  }
  return sections;
}

export function listRowMarkers(item: {
  pipeline_error: string | null;
  stalled: boolean;
  status?: string;
  approval_progress?: {
    reasons?: string[];
    departments?: Array<{ approval_status: string | null }>;
    final_document_available?: boolean;
  } | null;
}): string[] {
  const markers: string[] = [];
  if (item.pipeline_error) markers.push("Failed");
  if (item.stalled) markers.push("Stalled");
  const reasons = item.approval_progress?.reasons ?? [];
  if (reasons.includes("ceo_rejected")) markers.push("CEO rejected");
  if (reasons.some((reason) => reason.startsWith("section_rejected:"))) {
    markers.push("Section rejected");
  }
  if (item.status === "waiting_for_approval" || item.status === "done") {
    const departments = item.approval_progress?.departments ?? [];
    if (departments.length > 0) {
      const approved = departments.filter((row) => row.approval_status === "approved").length;
      markers.push(`${approved}/${departments.length} approved`);
    }
  }
  if (item.approval_progress?.final_document_available) markers.push("Document ready");
  return markers;
}
