import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  mergeServerList,
  parseTicketCreated,
  reconcileOnConnect,
  type RfpLiveEvent,
  type RfpLiveListItem,
} from "./rfpLive.ts";

function ticket(overrides: Partial<RfpLiveListItem> & Pick<RfpLiveListItem, "ticket_id">): RfpLiveListItem {
  return {
    status: "analyzing",
    raw_pdf_path: "raw.pdf",
    created_at: "2026-12-21T23:00:00Z",
    updated_at: "2026-12-21T23:00:00Z",
    pipeline_error: null,
    pipeline_failed_at: null,
    stalled: false,
    client_name: "Andes Tech Solutions",
    location: "Medellín",
    service_type: "recurring_catering",
    classifier_is_rfp: true,
    ...overrides,
  };
}

function event(overrides: Partial<RfpLiveEvent> = {}): RfpLiveEvent {
  return {
    ticket_id: "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    rfp_id: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
    client_name: "Andes Tech Solutions",
    location: "Medellín",
    service_type: "recurring_catering",
    status: "analyzing",
    created_at: "2026-12-21T23:24:27.949488Z",
    ...overrides,
  };
}

describe("parseTicketCreated", () => {
  it("accepts the live event and rejects other frames", () => {
    const parsed = parseTicketCreated({
      event: "rfp_ticket_created",
      data: JSON.stringify(event({ client_name: null, service_type: null })),
    });
    assert.equal(parsed?.client_name, null);
    assert.equal(parsed?.location, "Medellín");
    assert.equal(parseTicketCreated({ event: "message", data: "{}" }), null);
  });
});

describe("reconcileOnConnect", () => {
  it("treats confirmed tickets already on the first load as a baseline", () => {
    const listed = ticket({ ticket_id: "already" });
    const unclassified = ticket({
      ticket_id: "open",
      classifier_is_rfp: null,
    });
    const result = reconcileOnConnect({
      previouslyAnnounced: new Set(),
      hasEstablishedBaseline: false,
      bufferedEvents: [],
      listItems: [listed, unclassified],
    });
    assert.deepEqual(result.notifications, []);
    assert.equal(result.announced.has("already"), true);
    assert.equal(result.announced.has("open"), false);
  });

  it("notifies a ticket confirmed while the stream was down", () => {
    const first = reconcileOnConnect({
      previouslyAnnounced: new Set(),
      hasEstablishedBaseline: false,
      bufferedEvents: [],
      listItems: [ticket({ ticket_id: "later", classifier_is_rfp: null })],
    });
    const second = reconcileOnConnect({
      previouslyAnnounced: first.announced,
      hasEstablishedBaseline: true,
      bufferedEvents: [],
      listItems: [ticket({ ticket_id: "later", classifier_is_rfp: true, status: "intake_complete" })],
    });
    assert.equal(second.notifications.length, 1);
    assert.equal(second.notifications[0]?.ticket_id, "later");
    assert.equal(second.notifications[0]?.status, "intake_complete");
  });

  it("notifies an event that arrived while the list was loading and baselines the rest", () => {
    const arriving = event({ ticket_id: "during" });
    const result = reconcileOnConnect({
      previouslyAnnounced: new Set(),
      hasEstablishedBaseline: false,
      bufferedEvents: [arriving],
      listItems: [
        ticket({ ticket_id: "during", created_at: arriving.created_at }),
        ticket({ ticket_id: "older", created_at: "2026-12-21T22:00:00Z" }),
      ],
    });
    assert.deepEqual(
      result.notifications.map((notice) => notice.ticket_id),
      ["during"],
    );
    assert.equal(result.announced.has("older"), true);
    assert.equal(result.items.filter((item) => item.ticket_id === "during").length, 1);
  });

  it("keeps one notification and one row for a repeated ticket", () => {
    const result = reconcileOnConnect({
      previouslyAnnounced: new Set(),
      hasEstablishedBaseline: true,
      bufferedEvents: [event(), event()],
      listItems: [ticket({ ticket_id: event().ticket_id })],
    });
    assert.equal(result.notifications.length, 1);
    assert.equal(
      result.items.filter((item) => item.ticket_id === event().ticket_id).length,
      1,
    );
  });
});

describe("mergeServerList", () => {
  it("keeps a live row the poll has not returned yet", () => {
    const live = ticket({ ticket_id: "fresh", created_at: "2026-12-21T23:30:00Z" });
    const polled = ticket({ ticket_id: "old", created_at: "2026-12-21T22:00:00Z" });
    const merged = mergeServerList([live], [polled]);
    assert.deepEqual(
      merged.map((item) => item.ticket_id),
      ["fresh", "old"],
    );
  });
});
