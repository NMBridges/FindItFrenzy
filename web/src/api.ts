import type { Game, Leaderboard, Outline, Profile, Sdp, Session } from "./types";

let accessToken = "";

export function token() {
  return accessToken;
}

export function setToken(value: string) {
  accessToken = value || "";
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const response = await fetch(path, { ...options, headers, credentials: "include" });
  let body: unknown = null;
  const text = await response.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = { detail: text };
    }
  }
  if (!response.ok) {
    const detail = body && typeof body === "object" && "detail" in body && typeof body.detail === "string"
      ? body.detail
      : "Request failed.";
    throw new Error(detail);
  }
  return body as T;
}

let refreshInFlight: Promise<Session> | null = null;

export const api = {
  register: (email: string, password: string, displayName: string) =>
    request<Session>("/api/auth/register", { method: "POST", body: JSON.stringify({ email, password, display_name: displayName }) }),
  login: (email: string, password: string) =>
    request<Session>("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  guest: () => request<Session>("/api/auth/guest", { method: "POST" }),
  refresh: () => {
    if (!refreshInFlight) {
      refreshInFlight = request<Session>("/api/auth/refresh", { method: "POST" }).finally(() => {
        refreshInFlight = null;
      });
    }
    return refreshInFlight;
  },
  logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  me: () => request<Profile>("/api/me"),
  queue: () => request<{ type: string }>("/api/queue", { method: "POST" }),
  leaveQueue: () => request<{ type: string }>("/api/queue", { method: "DELETE" }),
  solo: (difficulty: string) => request<Game>("/api/solo", { method: "POST", body: JSON.stringify({ difficulty }) }),
  leaderboard: () => request<Leaderboard>("/api/leaderboard"),
  offer: (gameId: string, sdp: Sdp) => request<Sdp>(`/api/matches/${gameId}/offer`, { method: "POST", body: JSON.stringify(sdp) }),
  answer: (gameId: string, sdp: Sdp) => request<{ ok: boolean }>(`/api/matches/${gameId}/answer`, { method: "POST", body: JSON.stringify(sdp) }),
  frame: async (url: string) => {
    const response = await fetch(url, { headers: { Authorization: `Bearer ${accessToken}` } });
    if (!response.ok) throw new Error("Could not load the winning frame.");
    return response.blob();
  },
  outline: (url: string) => request<Outline>(url),
};
