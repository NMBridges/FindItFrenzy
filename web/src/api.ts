import type { Leaderboard, LobbyList, Outline, Profile, RoundPage, Session } from "./types";

let accessToken = "";

export function token() {
  return accessToken;
}

export function setToken(value: string) {
  accessToken = value || "";
}

let refreshInFlight: Promise<Session> | null = null;
let sessionListener: ((session: Session) => void) | null = null;

export function bindSession(listener: (session: Session) => void) {
  sessionListener = listener;
}

function applySession(session: Session) {
  setToken(session.access_token);
  sessionListener?.(session);
}

function refreshSession() {
  if (!refreshInFlight) {
    refreshInFlight = request<Session>("/api/auth/refresh", { method: "POST" }, false)
      .then((session) => {
        applySession(session);
        return session;
      })
      .finally(() => {
        refreshInFlight = null;
      });
  }
  return refreshInFlight;
}

async function recovered(): Promise<boolean> {
  try {
    await refreshSession();
    return true;
  } catch {
    return false;
  }
}

async function request<T>(path: string, options: RequestInit = {}, allowRefresh = true): Promise<T> {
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
  if (response.status === 401 && allowRefresh && !path.startsWith("/api/auth/")) {
    if (await recovered()) return request<T>(path, options, false);
  }
  if (!response.ok) {
    const detail = body && typeof body === "object" && "detail" in body && typeof body.detail === "string"
      ? body.detail
      : "Request failed.";
    throw new Error(detail);
  }
  return body as T;
}

async function authorizedBlob(url: string, allowRefresh = true): Promise<Blob> {
  const headers = new Headers();
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const response = await fetch(url, { headers });
  if (response.status === 401 && allowRefresh && (await recovered())) return authorizedBlob(url, false);
  if (!response.ok) throw new Error("Could not load the winning frame.");
  return response.blob();
}

export const api = {
  register: (email: string, password: string, displayName: string) =>
    request<Session>("/api/auth/register", { method: "POST", body: JSON.stringify({ email, password, display_name: displayName }) }),
  login: (email: string, password: string) =>
    request<Session>("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  guest: () => request<Session>("/api/auth/guest", { method: "POST" }),
  refresh: () => refreshSession(),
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
  lobbies: () => request<LobbyList>("/api/lobbies"),
  createLobby: (difficulty: string) =>
    request<{ lobby_id: string }>("/api/lobbies", { method: "POST", body: JSON.stringify({ difficulty }) }),
  credentials: (lobbyId: string) => request<{ url: string; token: string }>(`/api/lobbies/${lobbyId}/credentials`, { method: "POST" }),
  frame: (url: string) => authorizedBlob(url),
  outline: (url: string) => request<Outline>(url),
};
