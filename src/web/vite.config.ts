import fs from "node:fs";
import { fileURLToPath } from "node:url";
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

export default defineConfig({
  plugins: [react({ jsxImportSource: "haptics-jsx" })],
  resolve: {
    alias: {
      "haptics-jsx/jsx-runtime": fileURLToPath(new URL("./src/haptics-jsx/jsx-runtime.ts", import.meta.url)),
      "haptics-jsx/jsx-dev-runtime": fileURLToPath(new URL("./src/haptics-jsx/jsx-dev-runtime.ts", import.meta.url)),
    },
  },
  server: {
    https,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", ws: true, configure: quietProxyClose },
      // The local cell's gateway, which takes lobby sockets. Its CELL_GATEWAY_URL is left empty in dev.
      "/cell": { target: "http://127.0.0.1:8100", ws: true, configure: quietProxyClose },
      // LiveKit signaling. An https page cannot open a plain ws:// socket.
      "/rtc": { target: "http://127.0.0.1:7880", ws: true, configure: quietProxyClose },
      // Victory frame links, which dev.sh signs for this server. The Host header passes through
      // unchanged, since it is part of the signature MinIO checks.
      [`/${process.env.STORAGE_BUCKET || "finditfrenzy"}/`]: { target: "http://127.0.0.1:9000" },
    },
  },
});
