/** Reconnect delay, silence, and one-shot 401 refresh for the RFP stream. */

export const SSE_BACKOFF_START_MS = 1000;
export const SSE_BACKOFF_MAX_MS = 30_000;
export const SSE_SILENCE_MS = 45_000;

export function sseReconnectDelayMs(attempt: number): number {
  const step = Math.max(1, attempt);
  return Math.min(SSE_BACKOFF_MAX_MS, SSE_BACKOFF_START_MS * 2 ** (step - 1));
}

/**
 * A healthy connection (any frame, including keep-alive) resets the delay.
 * The next drop then starts again at the first step.
 */
export function nextReconnectAttempt(attempt: number, healthy: boolean): number {
  if (healthy) return 1;
  return attempt + 1;
}

export function streamIsSilent(opts: {
  openedAt: number;
  lastFrameAt: number | null;
  now: number;
  limitMs?: number;
}): boolean {
  const limit = opts.limitMs ?? SSE_SILENCE_MS;
  const mark = opts.lastFrameAt ?? opts.openedAt;
  return opts.now - mark >= limit;
}

export type StreamAuthResult = "ok" | "retry" | "sign-in";

/** Refresh at most once. A second 401, or a failed refresh, asks the user to sign in. */
export async function recoverStreamAuth(opts: {
  status: number;
  alreadyRefreshed: boolean;
  refresh: () => Promise<boolean>;
}): Promise<StreamAuthResult> {
  if (opts.status !== 401) return "ok";
  if (opts.alreadyRefreshed) return "sign-in";
  const refreshed = await opts.refresh();
  return refreshed ? "retry" : "sign-in";
}
