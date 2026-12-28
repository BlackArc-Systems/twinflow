// Run after npm run build. Use a temporary service workspace and one worker
// so overlapping test sessions do not affect the browser measurement.
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { mkdirSync, writeFileSync } from "node:fs";
const repetitions = 5;
const env = { ...process.env, TWINFLOW_TEST_WEB_ROOT: resolve("dist") };
for (const key of [
  "TWINFLOW_WEB",
  "TWINFLOW_WORKSPACE_ROOT",
  "PLAYWRIGHT_JSON_OUTPUT_FILE",
  "PLAYWRIGHT_JSON_OUTPUT_DIR",
  "PLAYWRIGHT_JSON_OUTPUT_NAME",
])
  delete env[key];
const run = spawnSync(
  process.execPath,
  [
    "node_modules/@playwright/test/cli.js",
    "test",
    "tests/browser/planner-performance.spec.ts",
    "--workers=1",
    "--repeat-each=" + repetitions,
    "--reporter=json",
  ],
  { encoding: "utf8", env, maxBuffer: 20 * 1024 * 1024 },
);
if (run.error) throw run.error;
if (!run.stdout) throw new Error(run.stderr || "No benchmark report received.");
const report = JSON.parse(run.stdout);
const results = report.suites
  .flatMap((s) => s.specs)
  .flatMap((s) => s.tests)
  .flatMap((t) => t.results);
const samples = results
  .filter((result) => result.status === "passed")
  .flatMap((result) =>
    result.attachments
      .filter((a) => a.name === "acme-journey")
      .map((a) => JSON.parse(Buffer.from(a.body, "base64").toString())),
  );
const summary = {
  generatedAt: new Date().toISOString(),
  method:
    "Automated Chromium fixture against local built assets and mocked Acme API. No operator or production latency measurements.",
  attempts: repetitions * 2,
  completed: samples.length,
  unsuccessful: repetitions * 2 - samples.length,
  profiles: [1440, 390].map((width) => {
    const selected = samples.filter((s) => s.viewport.width === width);
    const median = (key) => {
      const values = selected.map((s) => s[key]).sort((a, b) => a - b);
      if (!values.length) return null;
      return (
        (values[Math.floor((values.length - 1) / 2)] +
          values[Math.floor(values.length / 2)]) /
        2
      );
    };
    return {
      width,
      completed: selected.length,
      median: Object.fromEntries(
        [
          "queueMs",
          "evidenceMs",
          "comparisonMs",
          "totalMs",
          "evidenceClicks",
          "comparisonClicks",
          "scriptBytes",
        ].map((key) => [key, median(key)]),
      ),
    };
  }),
  samples,
};
mkdirSync("test-results", { recursive: true });
writeFileSync(
  "test-results/planner-benchmark.json",
  JSON.stringify(summary, null, 2) + "\n",
);
console.log(summary.method);
console.table(
  summary.profiles.map(({ width, completed, median }) => ({
    width,
    completed,
    ...median,
  })),
);
if (
  run.status !== 0 ||
  summary.unsuccessful ||
  summary.profiles.some((p) => p.completed !== repetitions)
) {
  console.error(
    run.stderr,
    results.flatMap((result) => result.errors).map((error) => error.message),
  );
  process.exitCode = 1;
}
