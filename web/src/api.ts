import { nearestRegion } from "./region";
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

const LINK_ATTEMPTS = 4;
const LINK_RETRY_MS = 750;

// Victory frames are served from storage through short links. A frame from a round that just
// ended can be a moment from having one, while the round's result reaches the global API.
async function stored(path: string): Promise<Response> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      const { url } = await request<{ url: string }>(path);
      const response = await fetch(url);
      if (response.ok) return response;
    } catch (err) {
      if (attempt >= LINK_ATTEMPTS) throw err;
    }
    if (attempt >= LINK_ATTEMPTS) throw new Error("Could not load the winning frame.");
    await new Promise((resolve) => window.setTimeout(resolve, LINK_RETRY_MS * attempt));
  }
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
  queue: async () =>
    request<{ type: string }>("/api/queue", { method: "POST", body: JSON.stringify({ region: await nearestRegion() }) }),
  leaveQueue: () => request<{ type: string }>("/api/queue", { method: "DELETE" }),
  solo: async (difficulty: string) =>
    request<object>("/api/solo", { method: "POST", body: JSON.stringify({ difficulty, region: await nearestRegion() }) }),
  leaderboard: (mode = "duel", difficulty = "") => {
    const params = new URLSearchParams({ mode });
    if (difficulty) params.set("difficulty", difficulty);
    return request<Leaderboard>(`/api/leaderboard?${params}`);
  },
  lobbies: () => request<LobbyList>("/api/lobbies"),
  createLobby: async (difficulty: string) =>
    request<{ lobby_id: string; gateway_url: string }>("/api/lobbies", {
      method: "POST",
      body: JSON.stringify({ difficulty, region: await nearestRegion() }),
    }),
  // gateway_url is where the lobby's cell takes sockets. Empty means this origin.
  credentials: (lobbyId: string) =>
    request<{ url: string; token: string; gateway_url: string }>(`/api/lobbies/${lobbyId}/credentials`, { method: "POST" }),
  frame: async (path: string) => (await stored(path)).blob(),
  outline: async (path: string) => (await (await stored(path)).json()) as Outline,
};
