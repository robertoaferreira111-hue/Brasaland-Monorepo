import { apiFetch, errorText } from "@/lib/session";

export type ChatSession = {
  session_id: string;
  agent_id: string;
  user_id: string;
  location_id: string;
  status: string;
  created_at: string;
};

export async function listChatLocations(): Promise<string[]> {
  const response = await apiFetch("/chat/locations");
  if (!response.ok) throw new Error(await errorText(response));
  const body = (await response.json()) as { locations?: string[] };
  return Array.isArray(body.locations) ? body.locations : [];
}

export async function createChatSession(locationId: string): Promise<ChatSession> {
  const response = await apiFetch("/chat/sessions", {
    method: "POST",
    body: JSON.stringify({ location_id: locationId }),
  });
  if (!response.ok) throw new Error(await errorText(response));
  return (await response.json()) as ChatSession;
}
