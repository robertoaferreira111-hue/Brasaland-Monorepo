import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { SseByteParser } from "./sseParse.ts";

const encoder = new TextEncoder();

function pushText(parser: SseByteParser, text: string) {
  return parser.push(encoder.encode(text));
}

describe("SseByteParser", () => {
  it("holds an incomplete frame and completes it on the next chunk", () => {
    const parser = new SseByteParser();
    const partial = pushText(parser, 'event: rfp_ticket_created\ndata: {"ticket_id":"a"');
    assert.equal(partial.sawFrame, false);
    assert.deepEqual(partial.messages, []);
    const rest = pushText(parser, "}\n\n");
    assert.equal(rest.sawFrame, true);
    assert.equal(rest.messages.length, 1);
    assert.equal(rest.messages[0]?.event, "rfp_ticket_created");
    assert.equal(rest.messages[0]?.data, '{"ticket_id":"a"}');
  });

  it("keeps a multi-byte character split across chunks", () => {
    const parser = new SseByteParser();
    const bytes = encoder.encode('data: {"location":"Medellín"}\n\n');
    const splitAt = bytes.findIndex((byte, index) => byte === 0xc3 && bytes[index + 1] === 0xad);
    assert.ok(splitAt > 0);
    const first = parser.push(bytes.slice(0, splitAt + 1));
    assert.equal(first.sawFrame, false);
    const second = parser.push(bytes.slice(splitAt + 1));
    assert.equal(second.messages[0]?.data, '{"location":"Medellín"}');
  });

  it("treats comments as frames and ignores them as messages", () => {
    const parser = new SseByteParser();
    const result = pushText(parser, ": connected\n\n: keepalive\n\n");
    assert.equal(result.sawFrame, true);
    assert.deepEqual(result.messages, []);
  });

  it("reads multiple data frames from one chunk", () => {
    const parser = new SseByteParser();
    const result = pushText(
      parser,
      "event: rfp_ticket_created\ndata: {\"n\":1}\n\nevent: rfp_ticket_created\ndata: {\"n\":2}\n\n",
    );
    assert.equal(result.messages.length, 2);
    assert.equal(result.messages[0]?.data, '{"n":1}');
    assert.equal(result.messages[1]?.data, '{"n":2}');
  });
});
