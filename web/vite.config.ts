import fs from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const cert = new URL("./certs/dev.pem", import.meta.url);
const key = new URL("./certs/dev-key.pem", import.meta.url);
const https = fs.existsSync(cert) && fs.existsSync(key)
  ? { cert: fs.readFileSync(cert), key: fs.readFileSync(key) }
  : undefined;

export default defineConfig({
  plugins: [react()],
  server: {
    https,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", ws: true },
      // LiveKit signaling. An https page cannot open a plain ws:// socket.
      "/rtc": { target: "http://127.0.0.1:7880", ws: true },
    },
  },
});
