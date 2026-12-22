"use client";

import ApiLink from "@/components/ApiLink";
import { displayStateLabel, displayValue, ticketDisplayState } from "@/lib/rfpDisplay";
import type { RfpNotice } from "@/lib/rfpLive";
import type { RfpLiveConnection } from "@/hooks/useRfpLiveStream";

const CONNECTION_COPY: Record<Exclude<RfpLiveConnection, "live">, string> = {
  connecting: "Connecting to live notifications…",
  reconnecting: "Live notifications are reconnecting.",
  "signed-out": "Live notifications stopped. Sign in again.",
};

export default function RfpLiveNotices({
  connection,
  notices,
  onDismiss,
}: {
  connection: RfpLiveConnection;
  notices: RfpNotice[];
  onDismiss: (ticketId: string) => void;
}) {
  return (
    <div className="rfp-live-stack">
      {connection !== "live" && (
        <p className="status-line rfp-live-status" role="status">
          {CONNECTION_COPY[connection]}
        </p>
      )}
      <div className="rfp-live-notices" aria-live="polite">
        {notices.map((notice) => (
          <article key={notice.ticket_id} className="rfp-live-notice">
            <div className="rfp-live-notice-head">
              <h2>Valid RFP confirmed</h2>
              <button type="button" className="button-secondary" onClick={() => onDismiss(notice.ticket_id)}>
                Dismiss
              </button>
            </div>
            <dl className="rfp-meta-grid">
              <div>
                <dt>Client</dt>
                <dd>{displayValue(notice.client_name)}</dd>
              </div>
              <div>
                <dt>Location</dt>
                <dd>{displayValue(notice.location)}</dd>
              </div>
              <div>
                <dt>Service</dt>
                <dd>{displayValue(notice.service_type)}</dd>
              </div>
              <div>
                <dt>Status</dt>
                <dd>
                  {displayStateLabel(
                    ticketDisplayState({
                      status: notice.status,
                      pipeline_error: null,
                      stalled: false,
                    }),
                  )}
                </dd>
              </div>
            </dl>
            <ApiLink href={`/rfp/${notice.ticket_id}`}>Open ticket</ApiLink>
          </article>
        ))}
      </div>
    </div>
  );
}
