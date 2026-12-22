import { resolveApiBase } from "@/lib/apiBase";
import { apiFetch, errorText } from "@/lib/session";

export { RFP_MAX_UPLOAD_BYTES, validatePdfClientSide } from "@/lib/rfpValidate";

export type RfpPart1Status = "analyzing" | "intake_complete" | "discarded";

export type RfpDepartmentSection = {
  department_id: string;
  key_aspects: string[];
  open_questions: string[];
  suggested_contact_role: string | null;
  section_refs: string[];
  prompt_context: string | null;
};

export type RfpMetadata = {
  client_name: string | null;
  location: string | null;
  service_type: string | null;
  scope: string | null;
  deadline: string | null;
  budget_range: string | null;
  departments_needed: string[] | null;
  readability_scores: Record<string, unknown> | null;
  classifier_is_rfp: boolean | null;
  classifier_confidence: number | null;
  classifier_reason: string | null;
  classifier_detected_departments: string[] | null;
  routing_notes: Record<string, unknown> | null;
};

export type RfpSynthesizerDepartment = {
  department?: string;
  needs?: string[];
  open_questions?: string[];
  contact?: string;
};

export type RfpSynthesizerPayload = {
  ticket_id?: string;
  routing_next?: string;
  summary?: string;
  by_department?: RfpSynthesizerDepartment[];
  readability_estimate?: string;
  departments_needed?: string[];
  part1_status?: string;
  contradictions?: unknown[];
  low_classifier_confidence?: boolean;
  classifier_confidence?: number | null;
  classifier_borderline_threshold?: number;
};

export type RfpApprovalProgress = {
  ready: boolean;
  reasons: string[];
  final_document_available: boolean;
  proposal_cycle_time_seconds: number | null;
  departments: Array<{
    department_id: string;
    approval_status: string | null;
    approver: string | null;
    approved_at: string | null;
    approval_time_seconds: number | null;
  }>;
};

export type RfpTicketListItem = {
  ticket_id: string;
  status: string;
  raw_pdf_path: string;
  created_at: string;
  updated_at: string;
  pipeline_error: string | null;
  pipeline_failed_at: string | null;
  stalled: boolean;
  client_name?: string | null;
  rfp_id?: string;
  location?: string | null;
  service_type?: string | null;
  classifier_is_rfp?: boolean | null;
  part2_progress?: Record<string, unknown> | null;
  approval_progress?: RfpApprovalProgress | null;
};

export type RfpTicketDetail = {
  ticket_id: string;
  rfp_id: string;
  status: string;
  raw_pdf_path: string;
  markdown_path: string | null;
  synthesizer_summary: string | null;
  synthesizer_payload: RfpSynthesizerPayload | null;
  pipeline_error: string | null;
  pipeline_failed_at: string | null;
  stalled: boolean;
  created_at: string;
  updated_at: string;
  analyzing_at: string | null;
  discarded_at: string | null;
  intake_complete_at: string | null;
  drafting_at?: string | null;
  under_evaluation_at?: string | null;
  needs_human_review_at?: string | null;
  waiting_for_approval_at?: string | null;
  done_at?: string | null;
  metadata: RfpMetadata | null;
  departments: RfpDepartmentSection[];
  assignment_tickets?: Array<Record<string, unknown>>;
  part2_progress?: Record<string, unknown> | null;
  average_iterations?: number | null;
  approval_progress?: RfpApprovalProgress | null;
};

export type RfpApprovalDepartment = {
  department_id: string;
  approval_status: string | null;
  owner: string;
  approver: string | null;
  approved_at: string | null;
  approval_time_seconds: number | null;
  change_rounds: number;
  change_limit_reached: boolean;
  needs_human_review: boolean;
  awaiting_decision: boolean;
  regenerating: boolean;
  regeneration_error: string | null;
  draft: string | null;
  evaluation: Record<string, unknown> | null;
};

export type RfpApprovalOverview = {
  ticket_id: string;
  status: string;
  ready: boolean;
  reasons: string[];
  proposal_cycle_time_seconds: number | null;
  annual_value: {
    amount_usd: string | null;
    source: string;
    actor: string | null;
    above_threshold: boolean | null;
  };
  final_document: {
    available: boolean;
    content_sha256: string | null;
    review_sha256: string | null;
    generated_at: string | null;
  };
  ceo_gate: {
    awaiting_decision: boolean;
    annual_value_usd: string | null;
    source: string | null;
    actor: string | null;
    departments_continue: boolean | null;
  };
  departments: RfpApprovalDepartment[];
  decisions: Array<{
    decision_id: string;
    department_id: string | null;
    decision: string;
    actor: string;
    comment: string | null;
    annual_value_usd: string | null;
    created_at: string;
  }>;
  arbitration: Array<{
    trigger_id: string;
    recorded: boolean;
    outcome: string | null;
    resolution: string | null;
    reason: string | null;
    round: number | null;
    arbiter: string | null;
    escalated: boolean;
    escalated_to: string | null;
  }>;
};

export type RfpApprovalTraceResponse = {
  ticket_id: string;
  traces: Array<Record<string, unknown>>;
};

export type RfpFinalDocumentResponse = {
  ticket_id: string;
  proposal_markdown: string;
  proposal_sha256: string;
  review_markdown: string | null;
  review_sha256: string | null;
  total_estimated_value: string | null;
  value_source: string | null;
  generated_at: string;
  sections: Array<Record<string, unknown>>;
};

export type RfpUploadAccepted = {
  ticket_id: string;
  status: string;
};

export type RfpTicketListResponse = {
  items: RfpTicketListItem[];
  limit: number;
};

async function unreachable(): Promise<never> {
  throw new Error(`The API is not reachable at ${resolveApiBase()}.`);
}

export async function uploadRfpPdf(file: File): Promise<RfpUploadAccepted> {
  const body = new FormData();
  body.append("file", file);
  let response: Response;
  try {
    response = await apiFetch("/rfp/upload", {
      method: "POST",
      body,
    });
  } catch (err) {
    if (err instanceof Error && err.message === "Not authenticated") throw err;
    if (err instanceof Error && err.message === "Session expired") throw err;
    await unreachable();
  }
  if (!response!.ok) throw new Error(await errorText(response!));
  return (await response!.json()) as RfpUploadAccepted;
}

export async function listRfpTickets(limit = 50): Promise<RfpTicketListResponse> {
  let response: Response;
  try {
    response = await apiFetch(`/rfp/tickets?limit=${limit}`);
  } catch (err) {
    if (err instanceof Error && err.message === "Not authenticated") throw err;
    if (err instanceof Error && err.message === "Session expired") throw err;
    await unreachable();
  }
  if (!response!.ok) throw new Error(await errorText(response!));
  return (await response!.json()) as RfpTicketListResponse;
}

export async function getRfpTicket(ticketId: string): Promise<RfpTicketDetail> {
  let response: Response;
  try {
    response = await apiFetch(`/rfp/tickets/${ticketId}`);
  } catch (err) {
    if (err instanceof Error && err.message === "Not authenticated") throw err;
    if (err instanceof Error && err.message === "Session expired") throw err;
    await unreachable();
  }
  if (response!.status === 404) throw new Error("Ticket not found");
  if (!response!.ok) throw new Error(await errorText(response!));
  return (await response!.json()) as RfpTicketDetail;
}

async function approvalFetch(path: string, options?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await apiFetch(path, options);
  } catch (err) {
    if (err instanceof Error && err.message === "Not authenticated") throw err;
    if (err instanceof Error && err.message === "Session expired") throw err;
    await unreachable();
  }
  return response!;
}

export async function startRfpApproval(ticketId: string): Promise<void> {
  const response = await approvalFetch(`/rfp/tickets/${ticketId}/approval/start`, {
    method: "POST",
  });
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
}

export async function getRfpApprovalOverview(ticketId: string): Promise<RfpApprovalOverview> {
  const response = await approvalFetch(`/rfp/tickets/${ticketId}/approval`);
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
  return (await response.json()) as RfpApprovalOverview;
}

export async function submitRfpDepartmentDecision(
  ticketId: string,
  departmentId: string,
  body: { decision: "approve" | "reject" | "request_changes"; actor: string; comment?: string },
): Promise<{ accepted: boolean; status: number }> {
  const response = await approvalFetch(
    `/rfp/tickets/${ticketId}/approval/decisions/${departmentId}`,
    {
      method: "POST",
      body: JSON.stringify(body),
    },
  );
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
  return { accepted: true, status: response.status };
}

export async function submitRfpCeoDecision(
  ticketId: string,
  body: {
    decision: "approve" | "reject";
    actor: string;
    annual_value_usd: string;
    comment?: string;
  },
): Promise<void> {
  const response = await approvalFetch(`/rfp/tickets/${ticketId}/approval/ceo`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
}

export async function submitRfpManualAnnualValue(
  ticketId: string,
  amountUsd: string,
): Promise<void> {
  const response = await approvalFetch(`/rfp/tickets/${ticketId}/approval/annual-value`, {
    method: "POST",
    body: JSON.stringify({ amount_usd: amountUsd }),
  });
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
}

export async function getRfpApprovalTrace(ticketId: string): Promise<RfpApprovalTraceResponse> {
  const response = await approvalFetch(`/rfp/tickets/${ticketId}/approval/trace`);
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
  return (await response.json()) as RfpApprovalTraceResponse;
}

export async function getRfpFinalDocument(
  ticketId: string,
): Promise<RfpFinalDocumentResponse> {
  const response = await approvalFetch(`/rfp/tickets/${ticketId}/approval/document`);
  if (response.status === 404) throw new Error("Ticket not found");
  if (!response.ok) throw new Error(await errorText(response));
  return (await response.json()) as RfpFinalDocumentResponse;
}
