import type { Leaderboard, Outline, Profile, RoundPage, Session } from "./types";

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
  rounds: (beforeId = "", mode = "") => {
    const params = new URLSearchParams({ limit: "20" });
    if (beforeId) params.set("before_id", beforeId);
    if (mode) params.set("mode", mode);
    return request<RoundPage>(`/api/rounds?${params}`);
  },
  queue: () => request<{ type: string }>("/api/queue", { method: "POST" }),
  leaveQueue: () => request<{ type: string }>("/api/queue", { method: "DELETE" }),
  solo: (difficulty: string) => request<object>("/api/solo", { method: "POST", body: JSON.stringify({ difficulty }) }),
  leaderboard: (mode = "duel", difficulty = "") => {
    const params = new URLSearchParams({ mode });
    if (difficulty) params.set("difficulty", difficulty);
    return request<Leaderboard>(`/api/leaderboard?${params}`);
  },
  credentials: (lobbyId: string) => request<{ url: string; token: string }>(`/api/lobbies/${lobbyId}/credentials`, { method: "POST" }),
  frame: async (url: string) => {
    const response = await fetch(url, { headers: { Authorization: `Bearer ${accessToken}` } });
    if (!response.ok) throw new Error("Could not load the winning frame.");
    return response.blob();
  },
  outline: (url: string) => request<Outline>(url),
};
