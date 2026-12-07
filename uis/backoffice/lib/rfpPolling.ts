/** Cadence for RFP ticket polling. Failed fetches back off; stalled is slower. */

export const RFP_POLL_ACTIVE_MS = 2500;
export const RFP_POLL_STALLED_MS = 15000;
export const RFP_POLL_BACKOFF_START_MS = 2000;
export const RFP_POLL_BACKOFF_MAX_MS = 30000;

export function rfpPollIntervalMs(stalled: boolean): number {
  return stalled ? RFP_POLL_STALLED_MS : RFP_POLL_ACTIVE_MS;
}

export function rfpPollBackoffMs(consecutiveFailures: number): number {
  const attempt = Math.max(1, consecutiveFailures);
  return Math.min(
    RFP_POLL_BACKOFF_MAX_MS,
    RFP_POLL_BACKOFF_START_MS * 2 ** (attempt - 1),
  );
}

export function shouldPollTicket(opts: {
  enabled: boolean;
  status: string | null | undefined;
  pipeline_error: string | null | undefined;
}): boolean {
  if (!opts.enabled || !opts.status) return false;
  // Part 1 in-flight only. Part 2 statuses and terminals do not keep polling.
  if (opts.status !== "analyzing") {
    return false;
  }
  return !opts.pipeline_error;
}
