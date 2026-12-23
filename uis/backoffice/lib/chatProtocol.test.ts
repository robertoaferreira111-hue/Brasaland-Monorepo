/**
 * Manager chat protocol checks.
 *
 *   node --experimental-strip-types --test lib/chatProtocol.test.ts
 */
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  applyChatEvent,
  chatCloseAction,
  chatReconnectDelayMs,
  chatSocketUrl,
  emptyChatState,
  nextChatAttempt,
  nextChatGone,
  outboundChatEvent,
} from "./chatProtocol.ts";

describe("chat reconnect and close codes", () => {
  it("backs off from one second and caps at thirty", () => {
    assert.equal(chatReconnectDelayMs(1), 1000);
    assert.equal(chatReconnectDelayMs(2), 2000);
    assert.equal(chatReconnectDelayMs(6), 30000);
    assert.equal(nextChatAttempt(3, true), 1);
    assert.equal(nextChatAttempt(3, false), 4);
  });

  it("maps close codes to sign-in, stop, gone, or reconnect", () => {
    assert.equal(chatCloseAction(4401), "sign-in");
    assert.equal(chatCloseAction(4403), "forbidden");
    assert.equal(chatCloseAction(4404), "gone");
    assert.equal(chatCloseAction(1013), "reconnect");
    assert.equal(chatCloseAction(1006), "reconnect");
  });

  it("clears a gone session when a new session id starts", () => {
    assert.equal(nextChatGone(false, false, 4404), true);
    assert.equal(nextChatGone(true, true), false);
    assert.equal(nextChatGone(true, false, 1013), true);
  });

  it("opens the socket without a query token", () => {
    assert.equal(
      chatSocketUrl("http://127.0.0.1:8000", "chat_abc"),
      "ws://127.0.0.1:8000/chat/ws/chat_abc",
    );
  });
});

describe("chat event handling", () => {
  it("keeps input locked until the snapshot arrives", () => {
    const waiting = emptyChatState("chat_1");
    const early = applyChatEvent(waiting, {
      event: "token_chunk",
      data: { token: "Hello" },
    });
    assert.equal(early.ready, false);
    assert.equal(early.messages.length, 0);
    const ready = applyChatEvent(waiting, {
      event: "session_snapshot",
      data: { session_id: "chat_1", messages: [] },
    });
    assert.equal(ready.ready, true);
  });

  it("appends chunks and does not replace the reply at completion", () => {
    let state = applyChatEvent(emptyChatState("chat_1"), {
      event: "session_snapshot",
      data: { session_id: "chat_1", messages: [] },
    });
    state = applyChatEvent(state, {
      event: "user_message",
      data: { text: "How many points for Gold?" },
    });
    state = applyChatEvent(state, { event: "token_chunk", data: { token: "Gold " } });
    state = applyChatEvent(state, { event: "token_chunk", data: { token: "starts at 50." } });
    state = applyChatEvent(state, {
      event: "generation_completed",
      data: { message_id: "msg_a" },
    });
    assert.equal(state.messages[1]?.content, "Gold starts at 50.");
    assert.equal(state.messages[1]?.status, "completed");
    assert.equal(state.generating, false);
  });

  it("sends an interrupt while a reply is generating", () => {
    assert.deepEqual(outboundChatEvent("chat_1", "Silver please", true), {
      event: "interrupt_requested",
      data: { session_id: "chat_1", new_input: "Silver please" },
    });
    assert.deepEqual(outboundChatEvent("chat_1", "Gold please", false), {
      event: "user_message",
      data: { session_id: "chat_1", text: "Gold please" },
    });
  });

  it("keeps an empty interrupted reply and shows the correction once", () => {
    let state = applyChatEvent(emptyChatState("chat_1"), {
      event: "session_snapshot",
      data: {
        session_id: "chat_1",
        messages: [
          {
            message_id: "msg_u",
            role: "user",
            content: "Gold?",
            status: "completed",
          },
        ],
      },
    });
    state = applyChatEvent(state, {
      event: "interrupt_requested",
      data: { new_input: "Silver please" },
    });
    state = applyChatEvent(state, {
      event: "interrupt_requested",
      data: { new_input: "Silver please" },
    });
    state = applyChatEvent(state, {
      event: "generation_interrupted",
      data: { message_id: "msg_partial", status: "interrupted" },
    });
    assert.equal(state.messages.filter((item) => item.role === "user").length, 2);
    assert.equal(state.messages[1]?.role, "assistant");
    assert.equal(state.messages[1]?.content, "");
    assert.equal(state.messages[1]?.status, "interrupted");
    assert.equal(state.messages[2]?.role, "user");
    assert.equal(state.messages[2]?.content, "Silver please");
  });

  it("replaces local state from a later snapshot", () => {
    let state = applyChatEvent(emptyChatState("chat_1"), {
      event: "session_snapshot",
      data: { session_id: "chat_1", messages: [] },
    });
    state = applyChatEvent(state, {
      event: "user_message",
      data: { text: "stale" },
    });
    state = applyChatEvent(state, {
      event: "session_snapshot",
      data: {
        session_id: "chat_1",
        messages: [
          {
            message_id: "msg_u",
            role: "user",
            content: "Gold?",
            status: "completed",
          },
          {
            message_id: "msg_a",
            role: "assistant",
            content: "Gold starts",
            status: "interrupted",
          },
        ],
      },
    });
    assert.equal(state.messages.length, 2);
    assert.equal(state.messages[1]?.status, "interrupted");
    assert.equal(state.messages[0]?.content, "Gold?");
  });

  it("shows blocked and failed replies from the server message", () => {
    let state = applyChatEvent(emptyChatState("chat_1"), {
      event: "session_snapshot",
      data: { session_id: "chat_1", messages: [] },
    });
    state = applyChatEvent(state, {
      event: "token_chunk",
      data: { token: "partial" },
    });
    state = applyChatEvent(state, {
      event: "error",
      data: { code: "output_blocked", message: "I cannot share that." },
    });
    assert.equal(state.messages[0]?.content, "I cannot share that.");
    assert.equal(state.error, "I cannot share that.");
    assert.equal(state.generating, false);

    state = applyChatEvent(state, {
      event: "token_chunk",
      data: { token: "Hello" },
    });
    state = applyChatEvent(state, {
      event: "error",
      data: {
        code: "generation_failed",
        message: "The reply could not be generated.",
      },
    });
    assert.equal(state.messages[1]?.content, "Hello");
    assert.equal(state.error, "The reply could not be generated.");
    assert.equal(state.generating, false);
  });

  it("does not treat generation_in_progress as a lost draft", () => {
    let state = applyChatEvent(emptyChatState("chat_1"), {
      event: "session_snapshot",
      data: { session_id: "chat_1", messages: [] },
    });
    state = applyChatEvent(state, {
      event: "error",
      data: {
        code: "generation_in_progress",
        message: "A reply is already being generated for this session.",
      },
    });
    assert.equal(state.generating, false);
    assert.match(state.error, /already being generated/);
  });
});
