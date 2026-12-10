/** Display helpers for the Part 3 approval UI. Values come from the API only. */

export const OWNERS = [
  "Camila Ospina",
  "Felipe Guerrero",
  "Lucía Fernández",
  "Jake Morrison",
] as const;

export const CEO_ACTOR = "Mariana Restrepo";

export type ApprovalProgressSummary = {
  ready?: boolean;
  reasons?: string[];
  final_document_available?: boolean;
  proposal_cycle_time_seconds?: number | null;
  departments?: Array<{
    department_id: string;
    approval_status: string | null;
    approver?: string | null;
    approved_at?: string | null;
    approval_time_seconds?: number | null;
  }>;
};

export function approvalProgressLabel(progress: ApprovalProgressSummary | null | undefined): string {
  const departments = progress?.departments ?? [];
  if (departments.length === 0) return "No active departments";
  const approved = departments.filter((row) => row.approval_status === "approved").length;
  return `${approved} of ${departments.length} departments approved`;
}

export function hasCeoRejection(progress: ApprovalProgressSummary | null | undefined): boolean {
  return (progress?.reasons ?? []).includes("ceo_rejected");
}

export function hasSectionRejection(progress: ApprovalProgressSummary | null | undefined): boolean {
  return (progress?.reasons ?? []).some((reason) => reason.startsWith("section_rejected:"));
}

export function formatDurationSeconds(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "not stated";
  if (value < 60) return `${value}s`;
  const minutes = Math.floor(value / 60);
  const seconds = value % 60;
  if (minutes < 60) return seconds ? `${minutes}m ${seconds}s` : `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  const rem = minutes % 60;
  return rem ? `${hours}h ${rem}m` : `${hours}h`;
}

const READINESS_COPY: Record<string, { label: string; clears: string }> = {
  annual_value_unknown: {
    label: "Annual contract value is unknown",
    clears: "Marketing records a manual USD annual value (when no parsed budget exists).",
  },
  ceo_pending: {
    label: "CEO approval is pending",
    clears: "Mariana Restrepo approves the exact annual value shown on the CEO gate.",
  },
  ceo_rejected: {
    label: "CEO rejected this annual value",
    clears: "This rejection is terminal for the current approval flow.",
  },
};

export function readinessItem(reason: string): { label: string; clears: string } {
  if (READINESS_COPY[reason]) return READINESS_COPY[reason];
  if (reason.startsWith("department_not_approved:")) {
    const department = reason.slice("department_not_approved:".length);
    return {
      label: `${department} has not approved yet`,
      clears: `The ${department} owner approves the pending draft.`,
    };
  }
  if (reason.startsWith("section_rejected:")) {
    const department = reason.slice("section_rejected:".length);
    return {
      label: `${department} rejected its section`,
      clears: "A rejected section blocks completion; the ticket cannot become done.",
    };
  }
  if (reason.startsWith("conflict_open:")) {
    const trigger = reason.slice("conflict_open:".length);
    return {
      label: `Open conflict: ${trigger}`,
      clears: "Forced changes finish and the affected owners re-approve.",
    };
  }
  if (reason.startsWith("conflict_unresolved_escalated:")) {
    const trigger = reason.slice("conflict_unresolved_escalated:".length);
    return {
      label: `Unresolved escalated conflict: ${trigger}`,
      clears: "Arbitration exhausted its rounds; completion stays blocked.",
    };
  }
  if (reason.startsWith("conflict_blocked_rejection:")) {
    const trigger = reason.slice("conflict_blocked_rejection:".length);
    return {
      label: `Conflict blocked by a rejection: ${trigger}`,
      clears: "A rejected section in that conflict cannot be force-changed.",
    };
  }
  return {
    label: reason,
    clears: "Clear the matching readiness condition on the ticket.",
  };
}

export function outcomeLabel(outcome: string | null | undefined): string {
  if (outcome === "fired") return "Fired";
  if (outcome === "not_fired") return "Not fired";
  if (outcome === "not_evaluable") return "Not evaluable (not a pass)";
  return outcome ?? "not recorded";
}

export function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

/** Small Markdown renderer for headings, bold, lists, and paragraphs. No dependency. */
export function renderMarkdownLite(source: string): string {
  const lines = (source || "").replaceAll("\r\n", "\n").split("\n");
  const html: string[] = [];
  let inList = false;
  let paragraph: string[] = [];

  const flushParagraph = () => {
    if (paragraph.length === 0) return;
    const text = paragraph.join(" ").trim();
    if (text) html.push(`<p>${inlineMarkdown(text)}</p>`);
    paragraph = [];
  };

  const closeList = () => {
    if (!inList) return;
    html.push("</ul>");
    inList = false;
  };

  for (const raw of lines) {
    const line = raw.trimEnd();
    const heading = /^(#{1,3})\s+(.+)$/.exec(line.trim());
    const bullet = /^[-*]\s+(.+)$/.exec(line.trim());
    if (!line.trim()) {
      flushParagraph();
      closeList();
      continue;
    }
    if (heading) {
      flushParagraph();
      closeList();
      const level = heading[1].length;
      html.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    if (bullet) {
      flushParagraph();
      if (!inList) {
        html.push("<ul>");
        inList = true;
      }
      html.push(`<li>${inlineMarkdown(bullet[1])}</li>`);
      continue;
    }
    closeList();
    paragraph.push(line.trim());
  }
  flushParagraph();
  closeList();
  return html.join("\n") || "<p></p>";
}

function inlineMarkdown(text: string): string {
  let escaped = escapeHtml(text);
  escaped = escaped.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  escaped = escaped.replace(/`([^`]+)`/g, "<code>$1</code>");
  return escaped;
}
