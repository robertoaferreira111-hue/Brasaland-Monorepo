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
  | "stalled";

export function ticketDisplayState(
  ticket: Pick<RfpTicketListItem | RfpTicketDetail, "status" | "pipeline_error" | "stalled">,
): RfpDisplayState {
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
}): string[] {
  const markers: string[] = [];
  if (item.pipeline_error) markers.push("Failed");
  if (item.stalled) markers.push("Stalled");
  return markers;
}
