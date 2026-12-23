"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { resolveApiBase } from "@/lib/apiBase";
import {
  applyChatEvent,
  chatCloseAction,
  chatReconnectDelayMs,
  chatSocketUrl,
  CHAT_SESSION_KEY,
  emptyChatState,
  nextChatAttempt,
  nextChatGone,
  outboundChatEvent,
  type ChatState,
} from "@/lib/chatProtocol";
import {
  ACCESS_KEY,
  clearSession,
  redirectToLogin,
  refreshSessionOnce,
} from "@/lib/session";

export type ChatConnection = "connecting" | "live" | "reconnecting" | "closed";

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

export function readStoredChatSession(): string {
  if (typeof window === "undefined") return "";
  return localStorage.getItem(CHAT_SESSION_KEY) || "";
}

export function storeChatSession(sessionId: string) {
  localStorage.setItem(CHAT_SESSION_KEY, sessionId);
}

export function clearStoredChatSession() {
  localStorage.removeItem(CHAT_SESSION_KEY);
}

export function useManagerChat(sessionId: string) {
  const [state, setState] = useState<ChatState>(() => emptyChatState(sessionId));
  const [connection, setConnection] = useState<ChatConnection>("connecting");
  const [gone, setGone] = useState(false);
  const socketRef = useRef<WebSocket | null>(null);
  const generatingRef = useRef(false);

  useEffect(() => {
    generatingRef.current = state.generating;
  }, [state.generating]);

  useEffect(() => {
    setGone((current) => nextChatGone(current, true));
    if (!sessionId) return;
    const parent = new AbortController();
    let stopped = false;
    let attempt = 1;
    let refreshed = false;

    const connect = async () => {
      while (!stopped && !parent.signal.aborted) {
        setConnection(attempt === 1 && !state.ready ? "connecting" : "reconnecting");
        setState((current) => ({ ...emptyChatState(sessionId), notice: current.notice }));
        const token = localStorage.getItem(ACCESS_KEY);
        if (!token) {
          redirectToLogin();
          return;
        }
        const socket = new WebSocket(chatSocketUrl(resolveApiBase(), sessionId));
        socketRef.current = socket;
        const opened = await new Promise<"open" | "closed">((resolve) => {
          socket.addEventListener("open", () => resolve("open"), { once: true });
          socket.addEventListener("close", () => resolve("closed"), { once: true });
        });
        if (stopped || parent.signal.aborted) {
          socket.close();
          return;
        }
        if (opened !== "open") {
          setConnection("reconnecting");
          await sleep(chatReconnectDelayMs(attempt), parent.signal);
          attempt = nextChatAttempt(attempt, false);
          continue;
        }
        socket.send(JSON.stringify({ token }));
        const closed = await new Promise<CloseEvent>((resolve) => {
          socket.addEventListener("message", (event) => {
            try {
              const payload = JSON.parse(String(event.data)) as {
                event?: string;
                data?: Record<string, unknown>;
              };
              setState((current) => applyChatEvent(current, payload));
              setConnection("live");
              attempt = nextChatAttempt(attempt, true);
            } catch {
              // Ignore a malformed frame and keep the socket.
            }
          });
          socket.addEventListener("close", (event) => resolve(event), { once: true });
        });
        socketRef.current = null;
        if (stopped || parent.signal.aborted) return;
        const action = chatCloseAction(closed.code);
        if (action === "sign-in") {
          if (!refreshed && (await refreshSessionOnce())) {
            refreshed = true;
            attempt = 1;
            continue;
          }
          clearSession();
          redirectToLogin();
          return;
        }
        if (action === "forbidden") {
          setConnection("closed");
          setState((current) => ({
            ...current,
            ready: false,
            error: "This chat session belongs to another account.",
          }));
          return;
        }
        if (action === "gone") {
          clearStoredChatSession();
          setGone((current) => nextChatGone(current, false, closed.code));
          setConnection("closed");
          setState((current) => ({
            ...current,
            ready: false,
            error: "That chat session is gone. Start a new session to continue.",
          }));
          return;
        }
        setConnection("reconnecting");
        setState((current) => ({ ...current, ready: false }));
        await sleep(chatReconnectDelayMs(attempt), parent.signal);
        attempt = nextChatAttempt(attempt, false);
      }
    };

    void connect();
    return () => {
      stopped = true;
      parent.abort();
      socketRef.current?.close();
      socketRef.current = null;
    };
    // The session id is the reconnect key. Snapshot readiness is local.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  const send = useCallback(
    (text: string) => {
      const socket = socketRef.current;
      if (!socket || socket.readyState !== WebSocket.OPEN) return false;
      socket.send(JSON.stringify(outboundChatEvent(sessionId, text, generatingRef.current)));
      return true;
    },
    [sessionId],
  );

  return { state, connection, gone, send };
}
