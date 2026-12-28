import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

test("real ERP baseline retains original candidates and confirms replay against the exact saved evidence", async ({
  page,
}) => {
  await page.goto(WEB + "/?page=integrations");
  await page.getByLabel("ERP snapshot JSON").setInputFiles({
    name: "erp-snapshot.json",
    mimeType: "application/json",
    buffer: await readFile(
      new URL(
        "../../../examples/erp-import-sample/erp-snapshot.json",
        import.meta.url,
      ),
    ),
  });
  await page.getByRole("button", { name: "Validate snapshot" }).click();
  const build = page.getByRole("button", { name: "Build ERP baseline" });
  await expect(build).toBeVisible();
  await build.click();
  const link = page.getByRole("link", { name: /Inspect portfolio/ });
  await expect(link).toBeVisible({ timeout: 20000 });
  const url = await link.getAttribute("href");
  const original = new URLSearchParams(url!).get("portfolio")!;
  await link.click();
  const evidence = page.getByRole("region", { name: "ERP portfolio evidence" });
  await expect(evidence.getByLabel("Saved portfolio ID")).toHaveValue(original);
  await expect(
    evidence.getByRole("table", { name: "Candidate evidence" }),
  ).toContainText("Verified");
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    evidence.getByRole("button", { name: "Export portfolio evidence" }).click(),
  ]);
  const saved = JSON.parse(await readFile(await download.path(), "utf8"));
  expect(saved).toMatchObject({
    portfolio_id: original,
    seed: 17,
    pipelines: ["baseline"],
    evidence_kind: "erp_portfolio_lineage/1",
  });
  await page.reload();
  await evidence
    .getByRole("button", { name: "Replay recorded portfolio" })
    .click();
  await expect(evidence.getByRole("status")).toContainText(
    "Matching replay confirmed",
    { timeout: 20000 },
  );
  const replay = evidence.getByRole("link", { name: /Inspect replay/ });
  await replay.click();
  await expect(
    evidence.getByRole("link", { name: "Original portfolio " + original }),
  ).toBeVisible();
  await expect(evidence).toContainText(saved.outcome_digest);
  await evidence.getByLabel("Saved portfolio ID").fill("new-record");
  await expect(evidence.getByRole("table")).toHaveCount(0);
  await expect(
    evidence.getByRole("button", { name: "Replay recorded portfolio" }),
  ).toHaveCount(0);
});

test("wrong ERP identifiers and changed solver evidence cannot confirm a replay", async ({
  page,
}) => {
  const portfolio = {
    portfolio_id: "one",
    problem_id: "p1",
    source: { system: "ERP" },
    evidence_kind: "erp_portfolio_lineage/1",
    outcome_digest: "outcome",
    candidates: [],
  };
  await page.route("**/api/workspace/portfolios/*/evidence", (route) =>
    route.fulfill({ json: portfolio }),
  );
  const keys: string[] = [];
  await page.route("**/api/workspace/portfolios/one/replay", (route) => {
    keys.push(route.request().postDataJSON().request_key);
    return route.fulfill({
      status: 409,
      json: { message: "Solver configuration changed." },
    });
  });
  await page.goto(WEB + "/?page=integrations&portfolio=wrong");
  const evidence = page.getByRole("region", { name: "ERP portfolio evidence" });
  await expect(evidence.getByRole("alert")).toContainText("does not identify");
  await evidence.getByLabel("Saved portfolio ID").fill("one");
  await evidence.getByRole("button", { name: "Open evidence" }).click();
  for (let i = 0; i < 2; i++) {
    await evidence
      .getByRole("button", { name: "Replay recorded portfolio" })
      .click();
    await expect(evidence.getByRole("alert")).toContainText(
      "Replay conflict. Solver configuration changed.",
    );
  }
  expect(keys).toHaveLength(2);
  expect(keys[0]).toBe(keys[1]);
  await expect(evidence.getByText(/Matching replay/)).toHaveCount(0);
});
