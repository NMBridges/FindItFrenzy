import type { ServerMessage, SocketHandlers } from "../types";

const RETRY_MS = [500, 1000, 2000, 5000];
const UNAUTHORIZED = 4401;

// Holds a socket open until close() is called, reconnecting whenever it drops.
// The server sends the player's current state first on every connection, so a reconnect catches up.
export function connectSocket(access: string, handlers: SocketHandlers) {
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  const url = `${protocol}://${window.location.host}/api/ws?access_token=${encodeURIComponent(access)}`;
  let socket: WebSocket | null = null;
  let timer: number | undefined;
  let failures = 0;
  let closed = false;

  function open() {
    const current = new WebSocket(url);
    socket = current;
    current.addEventListener("message", (event) => {
      failures = 0;
      const message = JSON.parse(String(event.data)) as ServerMessage;
      switch (message.type) {
        case "idle":
          handlers.onIdle();
          break;
        case "queued":
          handlers.onQueued();
          break;
        case "matched":
        case "solo":
          handlers.onPlay(message);
          break;
        case "countdown":
          handlers.onCountdown(message);
          break;
        case "started":
          handlers.onStarted(message);
          break;
        case "renegotiate":
          handlers.onRenegotiate(message);
          break;
        case "ended":
          handlers.onEnded(message);
          break;
        case "opponent_left":
          handlers.onOpponentLeft();
          break;
        case "closed":
          handlers.onClosed();
          break;
        default:
          break;
      }
    });
    current.addEventListener("close", (event) => {
      if (closed) return;
      if (event.code === UNAUTHORIZED) {
        // The same token would be refused again. A fresh one opens a new connection.
        closed = true;
        handlers.onUnauthorized();
        return;
      }
      timer = window.setTimeout(open, RETRY_MS[Math.min(failures, RETRY_MS.length - 1)]);
      failures += 1;
    });
  }

  open();
  return {
    close: () => {
      closed = true;
      window.clearTimeout(timer);
      socket?.close();
    },
  };
}
