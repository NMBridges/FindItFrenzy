import fs from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const cert = new URL("./certs/dev.pem", import.meta.url);
const key = new URL("./certs/dev-key.pem", import.meta.url);
const https = fs.existsSync(cert) && fs.existsSync(key)
  ? { cert: fs.readFileSync(cert), key: fs.readFileSync(key) }
  : undefined;

function quietProxyClose(proxy: { on: (event: string, handler: (...args: never[]) => void) => void }) {
  const listen = proxy.on.bind(proxy);
  proxy.on = (event, handler) => {
    if (event !== "proxyReqWs") {
      listen(event, handler);
      return;
    }
    listen(event, ((...args: never[]) => {
      handler(...args);
      const socket = args[2] as {
        listeners: (event: string) => Array<(err: NodeJS.ErrnoException) => void>;
        removeAllListeners: (event: string) => void;
        on: (event: string, fn: (err: NodeJS.ErrnoException) => void) => void;
      };
      const prior = socket.listeners("error");
      socket.removeAllListeners("error");
      socket.on("error", (err) => {
        const ended = err.code === "ECONNRESET" || err.code === "EPIPE" || err.message.includes("ended by the other party");
        if (ended) return;
        for (const fn of prior) fn(err);
      });
    }) as (...args: never[]) => void);
  };
}

function ogOrigin() {
  return {
    name: "og-origin",
    transformIndexHtml: {
      order: "pre" as const,
      handler(html: string, ctx: { server?: unknown }) {
        if (!ctx.server) return html;
        return html.replaceAll("__OG_ORIGIN__", "");
      },
    },
  };
}

export default defineConfig({
  plugins: [react(), ogOrigin()],
  server: {
    https,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", ws: true, configure: quietProxyClose },
      // LiveKit signaling. An https page cannot open a plain ws:// socket.
      "/rtc": { target: "http://127.0.0.1:7880", ws: true, configure: quietProxyClose },
    },
  },
});
