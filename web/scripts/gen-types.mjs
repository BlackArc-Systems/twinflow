import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import {
  PROCESS_TYPES,
  TYPES,
  processTypesText,
  typesText,
} from "./types-lib.mjs";

const check = process.argv.includes("--check");
for (const [path, contents] of [
  [TYPES, await typesText()],
  [PROCESS_TYPES, await processTypesText()],
]) {
  if (check) {
    if (readFileSync(path, "utf8") !== contents) {
      console.error(`${path} is stale. Run npm run gen:types.`);
      process.exitCode = 1;
    }
  } else {
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, contents);
    console.log(`wrote ${path}`);
  }
}
