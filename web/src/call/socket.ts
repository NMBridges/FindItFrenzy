import type { ServerMessage, SocketHandlers } from "../types";

export function connectSocket(access: string, handlers: SocketHandlers) {
  const protocol = window.location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${protocol}://${window.location.host}/api/ws?access_token=${encodeURIComponent(access)}`);
  socket.addEventListener("message", (event) => {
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
  return socket;
}
