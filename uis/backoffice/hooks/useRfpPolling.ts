"use client";

import { useEffect, useRef } from "react";
import { isTerminalTicket } from "@/lib/rfpDisplay";
import {
  rfpPollBackoffMs,
  rfpPollIntervalMs,
  shouldPollTicket,
} from "@/lib/rfpPolling";

type Pollable = {
  status: string;
  pipeline_error: string | null;
  stalled: boolean;
};

/**
 * Polls while the ticket is non-terminal. Stalled tickets use a slower cadence.
 * Failed fetches back off. Stops on unmount or terminal outcome.
 */
export function useRfpPolling(
  enabled: boolean,
  ticket: Pollable | null,
  refresh: () => Promise<void>,
) {
  const refreshRef = useRef(refresh);
  const stalled = Boolean(ticket?.stalled);
  const terminal = !shouldPollTicket({
    enabled: Boolean(enabled && ticket),
    status: ticket?.status,
    pipeline_error: ticket?.pipeline_error,
  });

  useEffect(() => {
    refreshRef.current = refresh;
  });

  useEffect(() => {
    if (terminal || !ticket) return;

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;

    const schedule = (delay: number) => {
      timer = setTimeout(() => {
        void tick();
      }, delay);
    };

    const tick = async () => {
      if (cancelled) return;
      try {
        await refreshRef.current();
        failures = 0;
        if (cancelled) return;
        schedule(rfpPollIntervalMs(stalled));
      } catch {
        if (cancelled) return;
        failures += 1;
        schedule(rfpPollBackoffMs(failures));
      }
    };

    schedule(rfpPollIntervalMs(stalled));
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
    // Cadence is fully described by enabled/terminal/stalled. List callers
    // pass a new proxy object each render, so ticket identity is omitted.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- see above
  }, [enabled, terminal, stalled]);
}

/** List polling while any ticket is still analyzing without a recorded error. */
export function useRfpListPolling(
  enabled: boolean,
  items: Pollable[],
  refresh: () => Promise<void>,
) {
  const inFlight = items.filter((item) => !isTerminalTicket(item));
  const hasActive = inFlight.length > 0;
  const allStalled = hasActive && inFlight.every((item) => item.stalled);
  const proxy: Pollable | null = hasActive
    ? { status: "analyzing", pipeline_error: null, stalled: allStalled }
    : null;
  useRfpPolling(enabled && hasActive, proxy, refresh);
}
