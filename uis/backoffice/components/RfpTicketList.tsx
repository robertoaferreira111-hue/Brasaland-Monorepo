"use client";

import { useCallback, useEffect, useState } from "react";
import ApiLink from "@/components/ApiLink";
import RfpLiveNotices from "@/components/RfpLiveNotices";
import RfpStatusBadge from "@/components/RfpStatusBadge";
import { useRfpListPolling } from "@/hooks/useRfpPolling";
import { useRfpLiveStream } from "@/hooks/useRfpLiveStream";
import { approvalProgressLabel } from "@/lib/rfpApprovalDisplay";
import {
  displayValue,
  formatTimestamp,
  listRowMarkers,
  shortTicketId,
} from "@/lib/rfpDisplay";
import { mergeServerList } from "@/lib/rfpLive";
import { listRfpTickets, type RfpTicketListItem } from "@/services/rfp";

export default function RfpTicketList({ refreshKey = 0 }: { refreshKey?: number }) {
  const [items, setItems] = useState<RfpTicketListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const data = await listRfpTickets(50);
    setItems((current) => mergeServerList(current, data.items));
    setError(null);
  }, []);

  const live = useRfpLiveStream(setItems);

  useEffect(() => {
    if (live.ready) setLoading(false);
  }, [live.ready]);

  useEffect(() => {
    if (refreshKey === 0) return;
    let cancelled = false;
    (async () => {
      try {
        await load();
        if (!cancelled) setError(null);
      } catch (err) {
        if (!cancelled) {
          setError(
            err instanceof Error ? err.message : "Ticket list could not be loaded.",
          );
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [load, refreshKey]);

  useRfpListPolling(!loading && !error, items, load);

  let body;
  if (loading && items.length === 0) {
    body = (
      <p className="status-line" role="status">
        Loading RFP tickets…
      </p>
    );
  } else if (error && items.length === 0) {
    body = (
      <div className="message message-error" role="alert">
        <p>{error}</p>
        <p className="recovery-hint">
          Confirm the API is running and try refreshing the page.
        </p>
      </div>
    );
  } else if (items.length === 0) {
    body = (
      <p className="message" role="status">
        No RFP tickets yet. Upload a PDF to start intake.
      </p>
    );
  } else {
    body = (
    <div className="table-wrap rfp-table-wrap">
      {error && (
        <p className="message message-error" role="alert">
          Live refresh failed: {error}. Showing the last loaded list.
        </p>
      )}
      <table className="rfp-ticket-table">
        <caption className="sr-only">RFP intake tickets, newest first</caption>
        <thead>
          <tr>
            <th scope="col">Ticket</th>
            <th scope="col">Status</th>
            <th scope="col">Approval</th>
            <th scope="col">Uploaded</th>
            <th scope="col">Client</th>
            <th scope="col">Notes</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const markers = listRowMarkers(item);
            return (
              <tr key={item.ticket_id}>
                <td>
                  <ApiLink href={`/rfp/${item.ticket_id}`}>
                    {shortTicketId(item.ticket_id)}…
                  </ApiLink>
                </td>
                <td>
                  <RfpStatusBadge
                    status={item.status}
                    pipeline_error={item.pipeline_error}
                    stalled={item.stalled}
                  />
                </td>
                <td>{approvalProgressLabel(item.approval_progress)}</td>
                <td>{formatTimestamp(item.created_at)}</td>
                <td>{displayValue(item.client_name)}</td>
                <td>
                  {markers.length > 0 ? (
                    <span className="rfp-markers">{markers.join(" · ")}</span>
                  ) : (
                    <span className="status-line">—</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
    );
  }

  return (
    <>
      <RfpLiveNotices
        connection={live.connection}
        notices={live.notices}
        onDismiss={live.dismiss}
      />
      {body}
    </>
  );
}
