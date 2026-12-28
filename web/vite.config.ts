import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import workspacePackage from "./package.json" with { type: "json" };

// twinflow web — dev server proxies /api to the local FastAPI backend.
// The backend defaults to uvicorn on :8000. If that port is taken by another
// program, start the API on a different port and point the proxy at it:
//   TWINFLOW_API_TARGET=http://127.0.0.1:8010 npm run dev
const apiTarget = process.env.TWINFLOW_API_TARGET ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [
    react(),
    {
      name: "twinflow-workspace-manifest",
      apply: "build",
      generateBundle() {
        this.emitFile({
          type: "asset",
          fileName: "workspace-build.json",
          source: JSON.stringify({ version: workspacePackage.version }) + "\n",
        });
      },
    },
  ],
  // Crawl every page at start, so a cold dev server does not find a new dependency
  // mid-session, re-bundle, and reload the page under a running browser test.
  optimizeDeps: { entries: ["index.html", "process.html", "report.html"] },
  server: {
    proxy: {
      "/docs": { target: apiTarget, changeOrigin: true },
      "/mcp": { target: apiTarget, changeOrigin: true },
      "/openapi.json": { target: apiTarget, changeOrigin: true },
      "/api": {
        target: apiTarget,
        changeOrigin: true,
      },
    },
  },
});
