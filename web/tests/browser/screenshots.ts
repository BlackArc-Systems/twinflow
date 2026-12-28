import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const web = fileURLToPath(new URL("../../", import.meta.url));
const directory = resolve(
  web,
  process.env.TWINFLOW_SCREENSHOT_DIR ?? "test-results/screenshots",
);

export const screenshotPath = (file: string) => join(directory, file);
