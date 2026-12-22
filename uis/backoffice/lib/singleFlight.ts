/** One shared promise for overlapping callers. The next call starts fresh. */

export function createSingleFlight<T>() {
  let inflight: Promise<T> | null = null;
  return (run: () => Promise<T>): Promise<T> => {
    if (!inflight) {
      inflight = run().finally(() => {
        inflight = null;
      });
    }
    return inflight;
  };
}
