import { token } from "../api";
import type { ClientMessage, LobbyHandlers, LobbyMessage, MatchmakingHandlers, MatchmakingMessage } from "../types";

const RETRY_MS = [500, 1000, 2000, 5000];
const UNAUTHORIZED = 4401;
const GONE = 4404;
// Failed connections in a row before asking the global API where the lobby is again.
const STUCK_AFTER = 4;

// Builds the URL again for each connection, so a reconnect carries the newest token and resume point.
function hold(
  url: () => string,
  onMessage: (raw: string) => void,
  onUnauthorized: () => void,
  onGone?: () => void,
  onStuck?: () => void,
) {
  let socket: WebSocket | null = null;
  let timer: number | undefined;
  let failures = 0;
  let closed = false;

  function open() {
    const current = new WebSocket(url());
    socket = current;
    current.addEventListener("message", (event) => {
      failures = 0;
      onMessage(String(event.data));
    });
    current.addEventListener("close", (event) => {
      if (closed) return;
      if (event.code === UNAUTHORIZED) {
        // The same token would be refused again. A fresh one opens a new connection.
        closed = true;
        onUnauthorized();
        return;
      }
      if (event.code === GONE && onGone) {
        closed = true;
        onGone();
        return;
      }
      timer = window.setTimeout(open, RETRY_MS[Math.min(failures, RETRY_MS.length - 1)]);
      failures += 1;
      if (failures === STUCK_AFTER) onStuck?.();
    });
  }

  open();
  return {
    send: (message: ClientMessage) => {
      if (socket?.readyState !== WebSocket.OPEN) return false;
      socket.send(JSON.stringify(message));
      return true;
    },
    close: () => {
      closed = true;
      window.clearTimeout(timer);
      socket?.close();
    },
  };
}

// `base` is a cell's gateway, such as https://naw-1.example.com. Empty means this origin.
function socketUrl(access: string, path: string, params: Record<string, string> = {}, base = "") {
  const origin = new URL(base || window.location.origin);
  const protocol = origin.protocol === "https:" ? "wss" : "ws";
  const query = new URLSearchParams({ access_token: token() || access, ...params });
  return `${protocol}://${origin.host}${path}?${query}`;
}

// Holds the matchmaking socket open until close() is called, reconnecting whenever it drops.
export function connectSocket(access: string, handlers: MatchmakingHandlers) {
  // The server repeats a recent match to a client that reconnects. Act on each match once.
  const readied = new Set<string>();
  return hold(() => socketUrl(access, "/api/matchmaking/ws"), (raw) => {
    const message = JSON.parse(raw) as MatchmakingMessage;
    switch (message.type) {
      case "idle":
        handlers.onIdle();
        break;
      case "queued":
        handlers.onQueued();
        break;
      case "ready":
        if (readied.has(message.game_id)) break;
        readied.add(message.game_id);
        handlers.onReady(message);
        break;
      case "error":
        handlers.onError(message.detail);
        break;
      default:
        break;
    }
  }, handlers.onUnauthorized);
}

// Holds a lobby socket open to the lobby's cell until close() is called, reconnecting whenever it drops.
// A reconnect asks for the events after the last one seen, and anything seen twice is dropped.
// When it keeps failing, `locate` asks the global API for the lobby's cell again, and an empty answer means
// the lobby is gone.
export function connectLobbySocket(
  access: string,
  lobbyId: string,
  gatewayUrl: string,
  handlers: LobbyHandlers,
  locate?: () => Promise<string | null>,
) {
  let lastSeq = 0;
  let base = gatewayUrl;
  let connection: ReturnType<typeof hold> | null = null;
  const url = () =>
    socketUrl(access, `/cell/lobbies/${lobbyId}/ws`, lastSeq ? { after: String(lastSeq) } : {}, base);
  const missing = () => {
    connection?.close();
    (handlers.onMissing ?? handlers.onClosed)();
  };
  const stuck = () => {
    void locate?.()
      .then((found) => {
        if (found === null) missing();
        else if (found) base = found;
      })
      .catch(() => undefined);
  };
  connection = hold(url, (raw) => {
    const message = JSON.parse(raw) as LobbyMessage & { seq?: number };
    if (typeof message.seq === "number") {
      if (message.seq <= lastSeq) return;
      lastSeq = message.seq;
    }
    switch (message.type) {
      case "round":
        handlers.onRound(message);
        break;
      case "countdown_start":
        handlers.onCountdown(message);
        break;
      case "warming_engine":
        handlers.onWarming();
        break;
      case "started":
        handlers.onStarted(message);
        break;
      case "ended":
        handlers.onEnded(message);
        break;
      case "victory":
        handlers.onVictory(message);
        break;
      case "ratings":
        handlers.onRatings(message);
        break;
      case "opponent_left":
        handlers.onOpponentLeft(message.user_id || "");
        break;
      case "participants":
        handlers.onParticipants(message.game_id, message.participants);
        break;
      case "closed":
        handlers.onClosed();
        break;
      case "rematch":
        handlers.onRematch(message);
        break;
      case "error":
        handlers.onError(message.detail);
        break;
      default:
        break;
    }
  }, handlers.onUnauthorized, missing, stuck);
  return connection;
}
