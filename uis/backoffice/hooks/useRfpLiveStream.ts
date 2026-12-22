"use client";

import { useEffect, useRef, useState } from "react";
import { resolveApiBase } from "@/lib/apiBase";
import {
  parseTicketCreated,
  reconcileOnConnect,
  upsertTicket,
  type RfpLiveEvent,
  type RfpNotice,
} from "@/lib/rfpLive";
import {
  nextReconnectAttempt,
  recoverStreamAuth,
  sseReconnectDelayMs,
  SSE_SILENCE_MS,
} from "@/lib/sseReconnect";
import { SseByteParser } from "@/lib/sseParse";
import {
  ACCESS_KEY,
  clearSession,
  redirectToLogin,
  refreshSessionOnce,
} from "@/lib/session";
import { listRfpTickets, type RfpTicketListItem } from "@/services/rfp";

export type RfpLiveConnection = "connecting" | "live" | "reconnecting" | "signed-out";

function sleep(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    const finish = () => {
      clearTimeout(timer);
      resolve();
    };
    if (signal.aborted) {
      finish();
      return;
    }
    signal.addEventListener("abort", finish, { once: true });
  });
}

/**
 * One fetch stream for the mounted RFP list. The stream opens before the
 * recovery list request. Any end, including a clean close, reconnects.
 * Unmount aborts the connection.
 */
export function useRfpLiveStream(
  setItems: (update: (current: RfpTicketListItem[]) => RfpTicketListItem[]) => void,
) {
  const [connection, setConnection] = useState<RfpLiveConnection>("connecting");
  const [notices, setNotices] = useState<RfpNotice[]>([]);
  const [ready, setReady] = useState(false);
  const setItemsRef = useRef(setItems);

  useEffect(() => {
    setItemsRef.current = setItems;
  });

  useEffect(() => {
    const parent = new AbortController();
    const announced = new Set<string>();
    let baseline = false;
    let stopped = false;

    const show = (batch: RfpNotice[]) => {
      const fresh = batch.filter((notice) => {
        if (announced.has(notice.ticket_id)) return false;
        announced.add(notice.ticket_id);
        return true;
      });
      if (fresh.length === 0) return;
      setNotices((current) => {
        const seen = new Set(current.map((item) => item.ticket_id));
        const adding = fresh.filter((notice) => !seen.has(notice.ticket_id));
        return adding.length === 0 ? current : [...current, ...adding];
      });
    };

    const applyLive = (event: RfpLiveEvent) => {
      setItemsRef.current((current) => upsertTicket(current, event));
      show([
        {
          ticket_id: event.ticket_id,
          client_name: event.client_name,
          location: event.location,
          service_type: event.service_type,
          status: event.status,
        },
      ]);
    };

    const openStream = async (
      signal: AbortSignal,
      alreadyRefreshed: boolean,
    ): Promise<Response | "sign-in" | "retry"> => {
      const token = localStorage.getItem(ACCESS_KEY);
      if (!token) return "sign-in";
      const response = await fetch(`${resolveApiBase()}/events/stream`, {
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "text/event-stream",
        },
        signal,
      });
      const decision = await recoverStreamAuth({
        status: response.status,
        alreadyRefreshed,
        refresh: refreshSessionOnce,
      });
      if (decision === "retry") {
        await response.body?.cancel().catch(() => undefined);
        return "retry";
      }
      if (decision === "sign-in") {
        await response.body?.cancel().catch(() => undefined);
        return "sign-in";
      }
      return response;
    };

    const signOut = () => {
      stopped = true;
      setConnection("signed-out");
      clearSession();
      redirectToLogin();
    };

    const run = async () => {
      let attempt = 0;
      while (!stopped && !parent.signal.aborted) {
        const attemptAbort = new AbortController();
        const stopAttempt = () => attemptAbort.abort();
        parent.signal.addEventListener("abort", stopAttempt);
        let silence = setTimeout(stopAttempt, SSE_SILENCE_MS);
        let healthy = false;
        const touch = () => {
          healthy = true;
          setConnection("live");
          clearTimeout(silence);
          silence = setTimeout(stopAttempt, SSE_SILENCE_MS);
        };
        try {
          let opened = await openStream(attemptAbort.signal, false);
          if (opened === "retry") opened = await openStream(attemptAbort.signal, true);
          if (opened === "sign-in" || opened === "retry") {
            signOut();
            return;
          }
          if (!opened.ok || !opened.body) {
            throw new Error(`Stream HTTP ${opened.status}`);
          }
          const reader = opened.body.getReader();
          const parser = new SseByteParser();
          const pending: RfpLiveEvent[] = [];
          let acceptingLive = false;
          const take = (event: RfpLiveEvent) => {
            if (acceptingLive) applyLive(event);
            else pending.push(event);
          };
          const listed = listRfpTickets(50);
          try {
            let readError: unknown = null;
            const reading = (async () => {
              while (!attemptAbort.signal.aborted) {
                const { done, value } = await reader.read();
                if (done) return;
                const parsed = parser.push(value);
                if (parsed.sawFrame) touch();
                for (const message of parsed.messages) {
                  const event = parseTicketCreated(message);
                  if (event) take(event);
                }
              }
            })().catch((error: unknown) => {
              readError = error;
            });
            const page = await listed;
            const snapshot = pending.splice(0, pending.length);
            const reconciled = reconcileOnConnect({
              previouslyAnnounced: announced,
              hasEstablishedBaseline: baseline,
              bufferedEvents: snapshot,
              listItems: page.items,
            });
            baseline = true;
            setReady(true);
            for (const id of reconciled.announced) announced.add(id);
            setItemsRef.current(() => reconciled.items);
            setNotices((current) => {
              const seen = new Set(current.map((item) => item.ticket_id));
              const adding = reconciled.notifications.filter(
                (notice) => !seen.has(notice.ticket_id),
              );
              return adding.length === 0 ? current : [...current, ...adding];
            });
            acceptingLive = true;
            for (const event of pending.splice(0, pending.length)) applyLive(event);
            await reading;
            if (readError) throw readError;
          } finally {
            await reader.cancel().catch(() => undefined);
          }
        } catch {
          if (stopped || parent.signal.aborted) return;
        } finally {
          clearTimeout(silence);
          parent.signal.removeEventListener("abort", stopAttempt);
          attemptAbort.abort();
        }
        if (stopped || parent.signal.aborted) return;
        attempt = nextReconnectAttempt(attempt, healthy);
        setConnection("reconnecting");
        await sleep(sseReconnectDelayMs(attempt), parent.signal);
      }
    };

    void run();
    return () => {
      stopped = true;
      parent.abort();
    };
  }, []);

  return {
    connection,
    ready,
    notices,
    dismiss(ticketId: string) {
      setNotices((current) => current.filter((item) => item.ticket_id !== ticketId));
    },
  };
}
