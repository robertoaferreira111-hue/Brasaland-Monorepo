/** Chat event, reconnect, and close-code rules for the manager page. */

export const CHAT_SESSION_KEY = "brasaland.chat.session_id";
export const CHAT_BACKOFF_START_MS = 1000;
export const CHAT_BACKOFF_MAX_MS = 30_000;

export type ChatRole = "user" | "assistant";
export type ChatStatus = "completed" | "streaming" | "interrupted";

export type ChatMessage = {
  message_id: string;
  role: ChatRole;
  content: string;
  status: ChatStatus;
};

export type ChatState = {
  sessionId: string;
  messages: ChatMessage[];
  ready: boolean;
  generating: boolean;
  error: string;
  notice: string;
};

export type ChatEvent = {
  event?: string;
  data?: Record<string, unknown>;
};

export type CloseAction = "sign-in" | "forbidden" | "gone" | "reconnect";

export function emptyChatState(sessionId = ""): ChatState {
  return {
    sessionId,
    messages: [],
    ready: false,
    generating: false,
    error: "",
    notice: "",
  };
}

export function chatReconnectDelayMs(attempt: number): number {
  const step = Math.max(1, attempt);
  return Math.min(CHAT_BACKOFF_MAX_MS, CHAT_BACKOFF_START_MS * 2 ** (step - 1));
}

export function nextChatAttempt(attempt: number, healthy: boolean): number {
  if (healthy) return 1;
  return attempt + 1;
}

export function chatCloseAction(code: number): CloseAction {
  if (code === 4401) return "sign-in";
  if (code === 4403) return "forbidden";
  if (code === 4404) return "gone";
  return "reconnect";
}

export function nextChatGone(
  currentGone: boolean,
  sessionChanged: boolean,
  closeCode?: number,
): boolean {
  if (sessionChanged) return false;
  if (closeCode !== undefined && chatCloseAction(closeCode) === "gone") return true;
  return currentGone;
}

export function chatSocketUrl(apiBase: string, sessionId: string): string {
  const base = apiBase.replace(/\/+$/, "");
  const wsBase = base.startsWith("https://")
    ? `wss://${base.slice("https://".length)}`
    : base.startsWith("http://")
      ? `ws://${base.slice("http://".length)}`
      : base;
  return `${wsBase}/chat/ws/${encodeURIComponent(sessionId)}`;
}

function asMessage(value: unknown): ChatMessage | null {
  if (!value || typeof value !== "object") return null;
  const item = value as Record<string, unknown>;
  if (typeof item.message_id !== "string") return null;
  if (item.role !== "user" && item.role !== "assistant") return null;
  if (typeof item.content !== "string") return null;
  if (
    item.status !== "completed" &&
    item.status !== "streaming" &&
    item.status !== "interrupted"
  ) {
    return null;
  }
  return {
    message_id: item.message_id,
    role: item.role,
    content: item.content,
    status: item.status,
  };
}

function lastAssistant(messages: ChatMessage[]): ChatMessage | undefined {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index]?.role === "assistant") return messages[index];
  }
  return undefined;
}

function replaceLastAssistant(
  messages: ChatMessage[],
  update: (message: ChatMessage) => ChatMessage,
): ChatMessage[] {
  const next = messages.slice();
  for (let index = next.length - 1; index >= 0; index -= 1) {
    const current = next[index];
    if (current?.role === "assistant") {
      next[index] = update(current);
      return next;
    }
  }
  return next;
}

function appendUser(messages: ChatMessage[], text: string): ChatMessage[] {
  const last = messages[messages.length - 1];
  if (last?.role === "user" && last.content === text) return messages;
  return [
    ...messages,
    {
      message_id: `local-user-${messages.length + 1}-${text}`,
      role: "user",
      content: text,
      status: "completed",
    },
  ];
}

function markTurnInterrupted(
  messages: ChatMessage[],
  messageId?: string,
): ChatMessage[] {
  const next = messages.slice();
  for (let index = next.length - 1; index >= 0; index -= 1) {
    const current = next[index];
    if (
      current?.role === "assistant" &&
      (current.status === "streaming" || current.status === "interrupted")
    ) {
      next[index] = {
        ...current,
        message_id: messageId || current.message_id,
        status: "interrupted",
      };
      return next;
    }
    if (current?.role === "assistant") break;
  }
  next.push({
    message_id: messageId || `local-interrupted-${next.length + 1}`,
    role: "assistant",
    content: "",
    status: "interrupted",
  });
  return next;
}

export function applyChatEvent(state: ChatState, payload: ChatEvent): ChatState {
  const event = payload.event;
  const data = payload.data ?? {};
  if (event === "session_snapshot") {
    const raw = Array.isArray(data.messages) ? data.messages : [];
    const messages = raw.map(asMessage).filter((item): item is ChatMessage => item !== null);
    const generating = messages.some(
      (message) => message.role === "assistant" && message.status === "streaming",
    );
    return {
      ...state,
      sessionId: typeof data.session_id === "string" ? data.session_id : state.sessionId,
      messages,
      ready: true,
      generating,
      error: "",
    };
  }
  if (!state.ready) return state;
  if (event === "user_message" && typeof data.text === "string") {
    return {
      ...state,
      messages: appendUser(state.messages, data.text),
      generating: true,
      error: "",
    };
  }
  if (event === "interrupt_requested" && typeof data.new_input === "string") {
    return {
      ...state,
      messages: appendUser(markTurnInterrupted(state.messages), data.new_input),
      generating: true,
      error: "",
    };
  }
  if (event === "token_chunk" && typeof data.token === "string") {
    const current = lastAssistant(state.messages);
    if (!current || current.status !== "streaming") {
      return {
        ...state,
        messages: [
          ...state.messages,
          {
            message_id: `local-assistant-${state.messages.length + 1}`,
            role: "assistant",
            content: data.token,
            status: "streaming",
          },
        ],
        generating: true,
      };
    }
    return {
      ...state,
      messages: replaceLastAssistant(state.messages, (message) => ({
        ...message,
        content: message.content + data.token,
        status: "streaming",
      })),
      generating: true,
    };
  }
  if (event === "generation_interrupted") {
    return {
      ...state,
      messages: markTurnInterrupted(
        state.messages,
        typeof data.message_id === "string" ? data.message_id : undefined,
      ),
      generating: true,
    };
  }
  if (event === "generation_completed") {
    return {
      ...state,
      messages: replaceLastAssistant(state.messages, (message) => ({
        ...message,
        message_id:
          typeof data.message_id === "string" ? data.message_id : message.message_id,
        status: "completed",
      })),
      generating: false,
    };
  }
  if (event === "error") {
    const code = typeof data.code === "string" ? data.code : "";
    const message = typeof data.message === "string" ? data.message : "The chat request failed.";
    if (code === "generation_in_progress") {
      return { ...state, error: message };
    }
    if (code === "output_blocked") {
      const current = lastAssistant(state.messages);
      const messages = current
        ? replaceLastAssistant(state.messages, (item) => ({
            ...item,
            content: message,
            status: "completed",
          }))
        : [
            ...state.messages,
            {
              message_id: `local-blocked-${state.messages.length + 1}`,
              role: "assistant" as const,
              content: message,
              status: "completed" as const,
            },
          ];
      return { ...state, messages, generating: false, error: message };
    }
    if (code === "generation_failed") {
      return {
        ...state,
        messages: replaceLastAssistant(state.messages, (item) => ({
          ...item,
          status: "completed",
        })),
        generating: false,
        error: message,
      };
    }
    return { ...state, error: message };
  }
  return state;
}

export function outboundChatEvent(
  sessionId: string,
  text: string,
  generating: boolean,
): { event: "user_message" | "interrupt_requested"; data: Record<string, string> } {
  if (generating) {
    return {
      event: "interrupt_requested",
      data: { session_id: sessionId, new_input: text },
    };
  }
  return {
    event: "user_message",
    data: { session_id: sessionId, text },
  };
}
