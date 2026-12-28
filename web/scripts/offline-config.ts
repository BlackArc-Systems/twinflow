import react from "@vitejs/plugin-react";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { defineConfig, type Plugin } from "vite";

// The inliner needs bundled module IDs to assemble the third-party notices.
function moduleList(outDir: string): Plugin {
  return {
    name: "twinflow-module-list",
    generateBundle() {
      const modules = [...this.getModuleIds()].filter((id) =>
        id.includes("node_modules"),
      );
      mkdirSync(outDir, { recursive: true });
      writeFileSync(
        join(outDir, "modules.json"),
        JSON.stringify(modules.sort()),
      );
    },
  };
}

export function offlineConfig(entry: "report" | "process") {
  const outDir = `dist-${entry}`;
  return defineConfig({
    plugins: [react(), moduleList(outDir)],
    base: "./",
    build: {
      outDir,
      emptyOutDir: true,
      cssCodeSplit: false,
      assetsInlineLimit: 100_000_000,
      modulePreload: false,
      reportCompressedSize: false,
      rolldownOptions: {
        input: `${entry}.html`,
        output: { codeSplitting: false },
      },
    },
  });
}
