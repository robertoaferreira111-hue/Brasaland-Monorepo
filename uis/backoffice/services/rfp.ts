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
  metadata: RfpMetadata | null;
  departments: RfpDepartmentSection[];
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
