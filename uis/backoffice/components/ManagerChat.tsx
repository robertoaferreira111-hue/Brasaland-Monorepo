"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import {
  clearStoredChatSession,
  readStoredChatSession,
  storeChatSession,
  useManagerChat,
} from "@/hooks/useManagerChat";
import { createChatSession, listChatLocations } from "@/services/chat";

function connectionLabel(connection: string, generating: boolean, ready: boolean) {
  if (connection === "reconnecting") return "Reconnecting to the chat.";
  if (connection === "connecting") return "Connecting to the chat.";
  if (connection === "closed") return "Chat connection closed.";
  if (!ready) return "Waiting for the conversation snapshot.";
  if (generating) return "The agent is writing a reply.";
  return "Connected.";
}

export default function ManagerChat() {
  const [locations, setLocations] = useState<string[]>([]);
  const [locationId, setLocationId] = useState("");
  const [sessionId, setSessionId] = useState("");
  const [draft, setDraft] = useState("");
  const [setupError, setSetupError] = useState("");
  const [loading, setLoading] = useState(true);
  const pendingDraft = useRef("");
  const chat = useManagerChat(sessionId);

  useEffect(() => {
    if (chat.state.error.includes("already being generated") && pendingDraft.current) {
      setDraft(pendingDraft.current);
    }
  }, [chat.state.error]);

  useEffect(() => {
    const stored = readStoredChatSession();
    if (stored) setSessionId(stored);
    void listChatLocations()
      .then((items) => {
        setLocations(items);
        setLocationId((current) => current || items[0] || "");
      })
      .catch((caught: unknown) => {
        setSetupError(caught instanceof Error ? caught.message : "Locations could not be loaded.");
      })
      .finally(() => setLoading(false));
  }, []);

  async function startSession(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!locationId) return;
    setSetupError("");
    try {
      const session = await createChatSession(locationId);
      storeChatSession(session.session_id);
      setSessionId(session.session_id);
    } catch (caught) {
      setSetupError(caught instanceof Error ? caught.message : "The session could not be started.");
    }
  }

  function startOver() {
    clearStoredChatSession();
    setSessionId("");
    setDraft("");
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || !chat.state.ready) return;
    pendingDraft.current = text;
    const sent = chat.send(text);
    if (sent) setDraft("");
  }

  const inputDisabled = !sessionId || !chat.state.ready || chat.connection !== "live";

  return (
    <>
      {!sessionId && (
        <section className="panel" aria-labelledby="chat-start-heading">
          <h2 id="chat-start-heading">Start a session</h2>
          <p className="status-line">
            Choose the restaurant for this conversation. The manager support agent
            answers from the location manuals and shift tools.
          </p>
          <form className="register-form" onSubmit={(event) => void startSession(event)}>
            <label>
              Location
              <select
                name="location_id"
                value={locationId}
                onChange={(event) => setLocationId(event.target.value)}
                disabled={loading || locations.length === 0}
                required
              >
                {locations.map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <button type="submit" disabled={loading || !locationId}>
              Start chat
            </button>
          </form>
          {setupError && (
            <p className="message message-error" role="alert">
              {setupError}
            </p>
          )}
        </section>
      )}

      {sessionId && (
        <section className="panel chat-panel" aria-labelledby="chat-log-heading">
          <div className="chat-toolbar">
            <h2 id="chat-log-heading">Conversation</h2>
            <button className="button-secondary" type="button" onClick={startOver}>
              New session
            </button>
          </div>
          <p className="status-line" role="status">
            {connectionLabel(chat.connection, chat.state.generating, chat.state.ready)}
          </p>
          {chat.gone && (
            <p className="message message-error" role="alert">
              That chat session is gone. Start a new session to continue.
            </p>
          )}
          <ol className="chat-log" aria-live="polite">
            {chat.state.messages.map((message) => (
              <li
                key={message.message_id}
                className={`chat-bubble chat-${message.role} ${
                  message.status === "interrupted" ? "is-interrupted" : ""
                }`}
              >
                <p className="chat-meta">
                  {message.role === "user" ? "You" : "Manager support"}
                  {message.status === "interrupted" ? " · Interrupted" : ""}
                  {message.status === "streaming" ? " · Writing" : ""}
                </p>
                <p className="chat-text">
                  {message.content || (message.status === "interrupted" ? "No reply text yet." : "")}
                </p>
              </li>
            ))}
          </ol>
          {chat.state.error && (
            <p className="message message-error" role="alert">
              {chat.state.error}
            </p>
          )}
          <form className="register-form chat-form" onSubmit={submit}>
            <label>
              Message
              <textarea
                name="message"
                rows={3}
                value={draft}
                disabled={inputDisabled}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    event.currentTarget.form?.requestSubmit();
                  }
                }}
              />
            </label>
            <button type="submit" disabled={inputDisabled || !draft.trim()}>
              {chat.state.generating ? "Interrupt and send" : "Send"}
            </button>
          </form>
        </section>
      )}
    </>
  );
}
