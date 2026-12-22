/** Merge live RFP events with the ticket list without announcing twice. */

import type { RfpTicketListItem } from "../services/rfp.ts";

export type RfpLiveEvent = {
  ticket_id: string;
  rfp_id: string;
  client_name: string | null;
  location: string | null;
  service_type: string | null;
  status: string;
  created_at: string;
};

export type RfpLiveListItem = RfpTicketListItem;

export type RfpNotice = {
  ticket_id: string;
  client_name: string | null;
  location: string | null;
  service_type: string | null;
  status: string;
};

const EVENT_KEYS = [
  "ticket_id",
  "rfp_id",
  "client_name",
  "location",
  "service_type",
  "status",
  "created_at",
] as const;

export function parseTicketCreated(message: {
  event: string;
  data: string;
}): RfpLiveEvent | null {
  if (message.event !== "rfp_ticket_created") return null;
  let body: unknown;
  try {
    body = JSON.parse(message.data);
  } catch {
    return null;
  }
  if (!body || typeof body !== "object") return null;
  const record = body as Record<string, unknown>;
  for (const key of EVENT_KEYS) {
    if (!(key in record)) return null;
  }
  if (typeof record.ticket_id !== "string" || typeof record.rfp_id !== "string") {
    return null;
  }
  if (typeof record.status !== "string" || typeof record.created_at !== "string") {
    return null;
  }
  return {
    ticket_id: record.ticket_id,
    rfp_id: record.rfp_id,
    client_name: nullableString(record.client_name),
    location: nullableString(record.location),
    service_type: nullableString(record.service_type),
    status: record.status,
    created_at: record.created_at,
  };
}

function nullableString(value: unknown): string | null {
  if (value == null) return null;
  return typeof value === "string" ? value : null;
}

export function isRecoverableConfirmation(item: {
  status: string;
  classifier_is_rfp?: boolean | null;
}): boolean {
  return item.classifier_is_rfp === true && item.status !== "discarded";
}

function blankItem(event: RfpLiveEvent): RfpLiveListItem {
  return {
    ticket_id: event.ticket_id,
    status: event.status,
    raw_pdf_path: "",
    created_at: event.created_at,
    updated_at: event.created_at,
    pipeline_error: null,
    pipeline_failed_at: null,
    stalled: false,
    client_name: event.client_name,
    rfp_id: event.rfp_id,
    location: event.location,
    service_type: event.service_type,
    classifier_is_rfp: true,
  };
}

export function upsertTicket(
  items: RfpLiveListItem[],
  event: RfpLiveEvent,
): RfpLiveListItem[] {
  const previous = items.find((item) => item.ticket_id === event.ticket_id);
  const next: RfpLiveListItem = previous
    ? {
        ...previous,
        status: event.status,
        created_at: event.created_at || previous.created_at,
        client_name: event.client_name,
        rfp_id: event.rfp_id,
        location: event.location,
        service_type: event.service_type,
        classifier_is_rfp: true,
      }
    : blankItem(event);
  return sortTickets([
    next,
    ...items.filter((item) => item.ticket_id !== event.ticket_id),
  ]);
}

export function mergeServerList(
  current: RfpLiveListItem[],
  incoming: RfpLiveListItem[],
): RfpLiveListItem[] {
  const incomingIds = new Set(incoming.map((item) => item.ticket_id));
  const extras = current.filter((item) => !incomingIds.has(item.ticket_id));
  const merged = incoming.map((item) => {
    const previous = current.find((row) => row.ticket_id === item.ticket_id);
    return previous ? { ...previous, ...item } : item;
  });
  return sortTickets([...merged, ...extras]);
}

function sortTickets(items: RfpLiveListItem[]): RfpLiveListItem[] {
  return [...items].sort((left, right) => right.created_at.localeCompare(left.created_at));
}

function noticeFrom(fields: RfpNotice): RfpNotice {
  return {
    ticket_id: fields.ticket_id,
    client_name: fields.client_name,
    location: fields.location,
    service_type: fields.service_type,
    status: fields.status,
  };
}

export function reconcileOnConnect(input: {
  previouslyAnnounced: ReadonlySet<string>;
  hasEstablishedBaseline: boolean;
  bufferedEvents: RfpLiveEvent[];
  listItems: RfpLiveListItem[];
}): {
  items: RfpLiveListItem[];
  notifications: RfpNotice[];
  announced: Set<string>;
} {
  const announced = new Set(input.previouslyAnnounced);
  const notifications: RfpNotice[] = [];
  let items = sortTickets(input.listItems);

  const announce = (notice: RfpNotice) => {
    if (announced.has(notice.ticket_id)) return;
    announced.add(notice.ticket_id);
    notifications.push(noticeFrom(notice));
  };

  for (const event of input.bufferedEvents) {
    items = upsertTicket(items, event);
    announce({
      ticket_id: event.ticket_id,
      client_name: event.client_name,
      location: event.location,
      service_type: event.service_type,
      status: event.status,
    });
  }

  for (const item of items) {
    if (!isRecoverableConfirmation(item)) continue;
    if (announced.has(item.ticket_id)) continue;
    if (!input.hasEstablishedBaseline) {
      announced.add(item.ticket_id);
      continue;
    }
    announce({
      ticket_id: item.ticket_id,
      client_name: item.client_name ?? null,
      location: item.location ?? null,
      service_type: item.service_type ?? null,
      status: item.status,
    });
  }

  return { items, notifications, announced };
}
