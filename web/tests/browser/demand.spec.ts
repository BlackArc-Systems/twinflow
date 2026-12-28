import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

test("saved demand example keeps override ownership, scoring, daily totals and exact export", async ({
  page,
}) => {
  await page.goto(WEB + "/?page=data");
  await page.getByRole("button", { name: "Use demand example" }).click();
  await page.getByRole("button", { name: "Save demand forecast" }).click();
  const evidence = page.getByRole("region", { name: "Demand evidence" });
  await expect(evidence).toContainText("Revision demo-1");
  await expect(evidence).toContainText("7 held-out days");
  const monday = evidence.getByRole("row", { name: /2026-12-21/ });
  await expect(monday.getByRole("cell")).toHaveText([
    "20",
    "30",
    "fixture-planner · Known Monday promotion in the example",
    "30",
    "40",
    "40",
  ]);
  const link = page.getByRole("link", { name: "Open saved demand forecast" });
  await expect(link).toHaveAttribute(
    "href",
    /^\?page=data&demand=df-[a-f0-9]{64}$/,
  );
  await link.click();
  await page.reload();
  await expect(monday).toContainText("fixture-planner");
  await page.setViewportSize({ width: 390, height: 844 });
  await evidence.getByLabel("Site and item").selectOption("1");
  await expect(monday.getByRole("cell")).toHaveText([
    "10",
    "10",
    "—",
    "10",
    "40",
    "40",
  ]);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  const audit = await new AxeBuilder({ page })
    .include(".ws-demand")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(audit.violations.map((v) => [v.id, v.nodes[0]?.target])).toEqual([]);
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    evidence.getByRole("button", { name: "Export forecast JSON" }).click(),
  ]);
  const saved = JSON.parse(await readFile(await download.path(), "utf8"));
  expect(saved.id).toBe(new URL(page.url()).searchParams.get("demand"));
  expect(saved.id).toBe("df-" + saved.input_sha256);
  expect(saved.series[0].overrides[0].owner).toBe("fixture-planner");
});

test("uploaded demand keeps totals by unit and retires previous evidence on file change", async ({
  page,
}) => {
  const source = JSON.parse(
    await readFile(
      new URL("../../../examples/data/demand-forecast.json", import.meta.url),
      "utf8",
    ),
  );
  source.series.push({
    site_id: "north",
    item_id: "wire",
    unit: "kg",
    history: Array(14).fill(5),
  });
  source.revision = "demo-mixed";
  await page.goto(WEB + "/?page=data&tab=demand");
  const file = page.getByLabel("Demand forecast JSON");
  const submit = page.getByRole("button", { name: "Save demand forecast" });
  await file.setInputFiles({
    name: "mixed.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(source)),
  });
  await submit.press("Enter");
  const evidence = page.getByRole("region", { name: "Demand evidence" });
  await expect(evidence).toContainText("demo-mixed");
  const monday = evidence.getByRole("row", { name: /2026-12-21/ });
  await expect(monday.getByRole("cell").last()).toHaveText("40");
  await evidence
    .getByLabel("Site and item")
    .selectOption({ label: "north · wire · kg" });
  await expect(monday.getByRole("cell")).toHaveText([
    "5",
    "5",
    "—",
    "5",
    "5",
    "5",
  ]);
  await file.setInputFiles({
    name: "bad.json",
    mimeType: "application/json",
    buffer: Buffer.from("{"),
  });
  await expect(evidence).toHaveCount(0);
  await submit.click();
  await expect(page.getByRole("alert")).toContainText("not valid JSON");
  await expect(evidence).toHaveCount(0);
});
test("a mismatched saved forecast cannot be viewed or exported", async ({
  page,
}) => {
  const id = "df-" + "a".repeat(64);
  await page.route("**/api/workspace/data/demand-forecasts/*", (r) =>
    r.fulfill({
      json: {
        id: "df-" + "b".repeat(64),
        input_sha256: "b".repeat(64),
        schema_version: "twinflow.demand-forecast/1",
      },
    }),
  );
  await page.goto(WEB + "/?page=data&demand=" + id);
  await expect(page.getByRole("alert")).toContainText("does not match");
  await expect(
    page.getByRole("button", { name: "Export forecast JSON" }),
  ).toHaveCount(0);
});
