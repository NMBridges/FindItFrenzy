import type { ClientMessage, LobbyHandlers, LobbyMessage, MatchmakingHandlers, MatchmakingMessage } from "../types";

const RETRY_MS = [500, 1000, 2000, 5000];
const UNAUTHORIZED = 4401;

function hold(url: string, onMessage: (raw: string) => void, onUnauthorized: () => void) {
  let socket: WebSocket | null = null;
  let timer: number | undefined;
  let failures = 0;
  let closed = false;

  function open() {
    const current = new WebSocket(url);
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
      timer = window.setTimeout(open, RETRY_MS[Math.min(failures, RETRY_MS.length - 1)]);
      failures += 1;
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

function socketUrl(access: string, path: string) {
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  return `${protocol}://${window.location.host}${path}?access_token=${encodeURIComponent(access)}`;
}

// Holds the matchmaking socket open until close() is called, reconnecting whenever it drops.
export function connectSocket(access: string, handlers: MatchmakingHandlers) {
  return hold(socketUrl(access, "/api/matchmaking/ws"), (raw) => {
    const message = JSON.parse(raw) as MatchmakingMessage;
    switch (message.type) {
      case "idle":
        handlers.onIdle();
        break;
      case "queued":
        handlers.onQueued();
        break;
      case "ready":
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

// Holds a lobby socket open until close() is called, reconnecting whenever it drops.
export function connectLobbySocket(access: string, lobbyId: string, handlers: LobbyHandlers) {
  return hold(socketUrl(access, `/api/lobbies/${lobbyId}/ws`), (raw) => {
    const message = JSON.parse(raw) as LobbyMessage;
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
      case "frame":
        handlers.onFrame(message);
        break;
      case "scan":
        handlers.onScan(message);
        break;
      case "error":
        handlers.onError(message.detail);
        break;
      default:
        break;
    }
  }, handlers.onUnauthorized);
}
