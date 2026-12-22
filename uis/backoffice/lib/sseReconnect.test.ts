import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  nextReconnectAttempt,
  recoverStreamAuth,
  sseReconnectDelayMs,
  SSE_SILENCE_MS,
  streamIsSilent,
} from "./sseReconnect.ts";

describe("sse reconnect backoff", () => {
  it("starts at one second, doubles, and caps at thirty seconds", () => {
    assert.equal(sseReconnectDelayMs(1), 1000);
    assert.equal(sseReconnectDelayMs(2), 2000);
    assert.equal(sseReconnectDelayMs(3), 4000);
    assert.equal(sseReconnectDelayMs(6), 30_000);
    assert.equal(sseReconnectDelayMs(8), 30_000);
  });

  it("resets only after a healthy connection", () => {
    let attempt = 0;
    attempt = nextReconnectAttempt(attempt, false);
    attempt = nextReconnectAttempt(attempt, false);
    assert.equal(sseReconnectDelayMs(attempt), 2000);
    attempt = nextReconnectAttempt(attempt, true);
    assert.equal(attempt, 1);
    assert.equal(sseReconnectDelayMs(attempt), 1000);
  });
});

describe("silent connection", () => {
  it("counts a missing first frame and a quiet open stream as dropped", () => {
    assert.equal(
      streamIsSilent({ openedAt: 0, lastFrameAt: null, now: SSE_SILENCE_MS - 1 }),
      false,
    );
    assert.equal(
      streamIsSilent({ openedAt: 0, lastFrameAt: null, now: SSE_SILENCE_MS }),
      true,
    );
    assert.equal(
      streamIsSilent({ openedAt: 0, lastFrameAt: 1_000, now: 1_000 + SSE_SILENCE_MS - 1 }),
      false,
    );
    assert.equal(
      streamIsSilent({ openedAt: 0, lastFrameAt: 1_000, now: 1_000 + SSE_SILENCE_MS }),
      true,
    );
  });
});

describe("stream 401", () => {
  it("refreshes once and retries", async () => {
    let calls = 0;
    const result = await recoverStreamAuth({
      status: 401,
      alreadyRefreshed: false,
      refresh: async () => {
        calls += 1;
        return true;
      },
    });
    assert.equal(result, "retry");
    assert.equal(calls, 1);
  });

  it("stops when the refresh fails", async () => {
    let calls = 0;
    const result = await recoverStreamAuth({
      status: 401,
      alreadyRefreshed: false,
      refresh: async () => {
        calls += 1;
        return false;
      },
    });
    assert.equal(result, "sign-in");
    assert.equal(calls, 1);
  });

  it("gives up on a second 401 after a refresh", async () => {
    let calls = 0;
    const result = await recoverStreamAuth({
      status: 401,
      alreadyRefreshed: true,
      refresh: async () => {
        calls += 1;
        return true;
      },
    });
    assert.equal(result, "sign-in");
    assert.equal(calls, 0);
  });
});
