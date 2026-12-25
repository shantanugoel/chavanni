import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { pageBuild } from "./page-build.plugin";
import { themeBoot } from "./theme-boot.plugin";
import { thirdPartyNotices } from "./third-party-notices.plugin";

const apiUrl = process.env.CHAVANNI_API_URL?.trim();
const apiPort = process.env.CHAVANNI_API_PORT?.trim();
const apiTarget =
  apiUrl || (apiPort ? `http://127.0.0.1:${apiPort}` : "http://127.0.0.1:8765");
const staticOutDir =
  process.env.CHAVANNI_STATIC_OUT_DIR?.trim() ||
  path.resolve(__dirname, "../src/chavanni/web/static");

export default defineConfig({
  plugins: [react(), tailwindcss(), themeBoot(), thirdPartyNotices(), pageBuild()],
  build: {
    outDir: staticOutDir,
    emptyOutDir: true,
    manifest: true,
    chunkSizeWarningLimit: 1200,
  },
  server: {
    proxy: {
      "/api": {
        target: apiTarget,
        changeOrigin: false,
        configure: (proxy) => {
          proxy.on("proxyRes", (proxyRes, req) => {
            const rawServer = proxyRes.headers["server"];
            const serverHeader = Array.isArray(rawServer)
              ? rawServer.join(" ")
              : rawServer ?? "";
            if (proxyRes.statusCode === 501 || /SimpleHTTP/i.test(serverHeader)) {
              const statusNote = proxyRes.statusCode
                ? `HTTP ${proxyRes.statusCode}`
                : "an unexpected response";
              const serverNote = serverHeader ? ` (Server: ${serverHeader})` : "";
              console.warn(
                `[chavanni] /api proxy received ${statusNote}${serverNote} from ${apiTarget} for ${req.method ?? "GET"} ${req.url ?? "/api"}. ` +
                  `Another server appears to be bound to this port instead of Chavanni. ` +
                  `Stop it or point the dev proxy at Chavanni with CHAVANNI_API_URL or CHAVANNI_API_PORT.`
              );
            }
          });
        },
      },
    },
  },
});
