// Measure every JS file the production HTML loads immediately. Feature chunks
// fetched after routing stay out of the initial workspace transfer budget.
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { gzipSync } from "node:zlib";

const root = resolve(process.argv[2] ?? "dist");
const html = await readFile(resolve(root, "index.html"), "utf8");
const paths = new Set();
for (const [tag] of html.matchAll(/<(?:script|link)\b[^>]*>/gi)) {
  if (!/^<script\b/i.test(tag) && !/\brel=["']modulepreload["']/i.test(tag))
    continue;
  const path = /\b(?:src|href)=["']([^"']+)["']/i.exec(tag)?.[1];
  if (!path) continue;
  const url = new URL(path, "https://workspace.invalid/");
  if (url.origin !== "https://workspace.invalid")
    throw new Error("External script in workspace entry.");
  paths.add(url.pathname.slice(1));
}
if (!paths.size) throw new Error("No workspace entry scripts found.");
let bytes = 0,
  gzip = 0;
for (const path of paths) {
  const source = await readFile(resolve(root, path));
  bytes += source.length;
  gzip += gzipSync(source).length;
}
console.log(
  `Initial workspace JS · ${bytes} bytes raw · ${gzip} bytes gzip · ${paths.size} files`,
);
if (bytes > 256 * 1024 || gzip > 84 * 1024) {
  throw new Error(
    "Workspace entry exceeds 256 KiB raw or 84 KiB gzip. Check initial imports before increasing this budget.",
  );
}
