/** Incremental SSE parser. Chunks may split frames or UTF-8 characters. */

export type SseMessage = {
  event: string;
  data: string;
};

export type SsePushResult = {
  messages: SseMessage[];
  /** A complete SSE block arrived, including a comment-only keep-alive. */
  sawFrame: boolean;
};

export class SseByteParser {
  private readonly decoder = new TextDecoder("utf-8", { fatal: false });
  private buffer = "";

  push(chunk: Uint8Array): SsePushResult {
    this.buffer += this.decoder.decode(chunk, { stream: true });
    return this.drain();
  }

  private drain(): SsePushResult {
    const messages: SseMessage[] = [];
    let sawFrame = false;
    while (true) {
      const splitAt = this.buffer.indexOf("\n\n");
      if (splitAt < 0) break;
      const raw = this.buffer.slice(0, splitAt);
      this.buffer = this.buffer.slice(splitAt + 2);
      sawFrame = true;
      const message = parseSseFrame(raw);
      if (message) messages.push(message);
    }
    return { messages, sawFrame };
  }
}

export function parseSseFrame(raw: string): SseMessage | null {
  const normalized = raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  let event = "message";
  const dataLines: string[] = [];
  let sawData = false;
  for (const line of normalized.split("\n")) {
    if (line.length === 0 || line.startsWith(":")) continue;
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
      continue;
    }
    if (line.startsWith("data:")) {
      sawData = true;
      let value = line.slice("data:".length);
      if (value.startsWith(" ")) value = value.slice(1);
      dataLines.push(value);
    }
  }
  if (!sawData) return null;
  return { event, data: dataLines.join("\n") };
}
