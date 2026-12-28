import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

async function enterOrder(page: Page) {
  await page.getByText("Assess a rush order", { exact: true }).press("Enter");
  const form = page.getByRole("form", { name: "Rush order" });
  await form.getByLabel("New order ID").fill("RUSH-17");
  await form.getByLabel("Item ID").fill("SPR-001");
  await form.getByLabel("Quantity").fill("1");
  await form.getByLabel("Routing ID").fill("RT-SPR-001");
  const date = form.getByLabel("Requested date and time (UTC)");
  await date.fill("2026-10-10T08:00");
  const submit = form.getByRole("button", { name: "Assess order" });
  await expect(submit).toBeDisabled();
  await date.fill("2026-10-22T22:00");
  await expect(form).toContainText("17:00:00");
  return submit;
}

test("Ridgeview snapshot → verified baseline → provisional rush schedule with plant dates", async ({
  page,
  request,
}) => {
  const snapshot = JSON.parse(
    await readFile(
      new URL(
        "../../../examples/erp-import-sample/erp-snapshot.json",
        import.meta.url,
      ),
      "utf8",
    ),
  );
  const built = await request.post(WEB + "/api/workspace/erp/problems", {
    data: { snapshot },
  });
  expect(built.ok()).toBe(true);
  const { problem_id } = await built.json();
  const saved = await request.post(WEB + "/api/workspace/plans/portfolio", {
    data: {
      problem_id,
      portfolio: ["baseline"],
      seed: 17,
      time_budget_seconds: 2,
      request_key: crypto.randomUUID(),
    },
  });
  expect(saved.ok()).toBe(true);
  const { portfolio_id, plan_ids } = await saved.json();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(
    WEB + "/?page=integrations&portfolio=" + encodeURIComponent(portfolio_id),
  );
  const submit = await enterOrder(page);
  await expect(page.getByLabel("Verified source plan")).toHaveValue(
    plan_ids[0],
  );
  const reply = page.waitForResponse((r) => r.url().endsWith("/rush"));
  await submit.press("Enter");
  const response = await reply;
  const body = await response.json();
  expect(body).toMatchObject({
    problem_id,
    previous_plan_id: plan_ids[0],
    verified: true,
    date_estimate: {
      order_id: "RUSH-17",
      item_id: "SPR-001",
      quantity: 1,
      meets_requested_date: expect.any(Boolean),
    },
  });
  const result = page.getByRole("region", { name: "Rush assessment" });
  await expect(result).toContainText(body.plan_id);
  await expect(result).toContainText("Planned route finish");
  await expect(result.getByRole("status")).toContainText(
    body.date_estimate.meets_requested_date ? "Route meets" : "Route misses",
  );
  await expect(
    page.getByText(/Material availability and shortage checks are unavailable/),
  ).toBeVisible();
  await expect(result.getByRole("heading", { level: 3 })).toBeFocused();
  await page.getByLabel("Bill of materials ID").fill("BOM-SPR-001");
  await page.getByLabel("Material site ID").fill("MAIN");
  await expect(result).toHaveCount(0);
  const checked = page.waitForResponse((r) => r.url().endsWith("/rush"));
  await submit.press("Enter");
  const output = await (await checked).json();
  expect(output.material_evidence).toMatchObject({
    status: "short",
    site_id: "MAIN",
    bom_id: "BOM-SPR-001",
    bom_revision: "A",
  });
  await expect(result.getByRole("status")).toContainText("Material shortage");
  const materials = result.getByRole("region", { name: "Direct materials" });
  await expect(materials).toContainText("revision A");
  const row = materials.getByRole("row", { name: /WIRE-MW-0.8/ });
  await expect(row).toContainText("inventory_balance");
  await expect(row.getByRole("cell").nth(1)).toHaveText("68.628");
  await expect(row.getByRole("cell").nth(4)).toHaveText("0.0541");
  await expect(row.getByRole("cell").nth(5)).toHaveText("0.0541");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  const audit = await new AxeBuilder({ page })
    .include(".ws-rush")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(audit.violations.map((v) => [v.id, v.nodes[0]?.target])).toEqual([]);
  await page.getByLabel("Item ID").fill("NO-SUCH-ITEM");
  await expect(result).toHaveCount(0);
  await submit.click();
  await expect(page.locator(".ws-rush").getByRole("alert")).toContainText(
    /routing/i,
  );
  await expect(result).toHaveCount(0);
});

const portfolio = {
  portfolio_id: "saved",
  problem_id: "p1",
  as_of: "2026-10-12T10:00:00Z",
  plant_timezone: "America/Chicago",
  evidence_kind: "erp_portfolio_lineage/1",
  outcome_digest: "outcome",
  source: { system: "ERP" },
  candidates: [
    { plan_id: "verified-1", candidate_id: "one", verified: true, digest: "a" },
    { plan_id: "invalid-1", candidate_id: "two", verified: false, digest: "b" },
  ],
};
const rush = {
  plan_id: "new-plan",
  previous_plan_id: "verified-1",
  problem_id: "p1",
  evidence_kind: "rush_insert",
  validity: "provisional",
  status: "FEASIBLE",
  verified: true,
  date_estimate: {
    order_id: "RUSH-17",
    item_id: "SPR-001",
    quantity: 1,
    requested_due_at: "2026-10-22T22:00:00Z",
    planned_shop_finish_at: "2026-10-21T10:00:00Z",
    planned_route_finish_at: "2026-10-21T11:00:00Z",
    meets_requested_date: true,
  },
  displaced_commitments: [
    {
      job_id: "MO-28",
      shop_due_at: "2026-10-20T11:00:00Z",
      before_shop_finish_at: "2026-10-20T10:55:00Z",
      after_shop_finish_at: "2026-10-20T11:10:00Z",
      added_lateness_seconds: 600,
    },
  ],
  relaxations: [
    {
      job_id: "MO-28",
      old_due: 694800,
      new_due: 695400,
      reason: "Rush insertion",
    },
  ],
};

test("rush retries are scoped to the verified plan and edits retire in-flight or mismatched evidence", async ({
  page,
}) => {
  const keys: string[] = [];
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/api/workspace/portfolios/saved/evidence", (r) =>
    r.fulfill({ json: portfolio }),
  );
  await page.route("**/api/workspace/plans/verified-1/rush", async (route) => {
    const request = route.request().postDataJSON();
    keys.push(request.request_key);
    expect(request.plan_id).toBe("verified-1");
    expect(request.rush.due).toBe("2026-10-22T22:00:00.000Z");
    if (keys.length === 1)
      return route.fulfill({
        status: 403,
        json: { message: "The plan scope is required." },
      });
    if (keys.length === 2)
      return route.fulfill({
        json: { ...rush, previous_plan_id: "someone-else" },
      });
    if (keys.length === 3) await waiting;
    await route.fulfill({
      json: {
        ...rush,
        date_estimate: {
          ...rush.date_estimate,
          quantity: request.rush.quantity,
        },
      },
    });
  });
  await page.goto(WEB + "/?page=integrations&portfolio=saved");
  const submit = await enterOrder(page);
  await expect(page.getByRole("option", { name: /invalid-1/ })).toHaveCount(0);
  const alert = page.locator(".ws-rush").getByRole("alert");
  await submit.click();
  await expect(alert).toContainText("plan scope");
  await submit.click();
  await expect(alert).toContainText("does not match");
  const result = page.getByRole("region", { name: "Rush assessment" });
  await expect(result).toHaveCount(0);
  await submit.click();
  await expect.poll(() => keys.length).toBe(3);
  await page.getByLabel("Quantity").fill("2");
  const stale = page.waitForResponse((r) => r.url().endsWith("/rush"));
  release();
  await stale;
  await expect(submit).toBeEnabled();
  await expect(result).toHaveCount(0);
  await submit.click();
  await expect(result).toContainText("Review affected orders");
  await expect(result).toContainText("2 × SPR-001");
  await expect(result.getByRole("row", { name: /MO-28/ })).toContainText(
    "600 s",
  );
  await expect(result).toContainText("Rush insertion");
  expect(new Set(keys.slice(0, 3)).size).toBe(1);
  expect(keys[3]).not.toBe(keys[0]);
  await page.getByLabel("Saved portfolio ID").fill("other");
  await expect(result).toHaveCount(0);
  await expect(submit).toHaveCount(0);
});

test("unverified source and solver outcomes cannot imply a date or zero displacement", async ({
  page,
}) => {
  await page.route("**/api/workspace/portfolios/blocked/evidence", (route) =>
    route.fulfill({
      json: {
        ...portfolio,
        portfolio_id: "blocked",
        candidates: [portfolio.candidates[1]],
      },
    }),
  );
  await page.goto(WEB + "/?page=integrations&portfolio=blocked");
  await expect(page.getByText(/Rush assessment unavailable/)).toBeVisible();
  await expect(
    page.getByText("Assess a rush order", { exact: true }),
  ).toHaveCount(0);

  await page.route("**/api/workspace/portfolios/saved/evidence", (route) =>
    route.fulfill({ json: portfolio }),
  );
  await page.route("**/api/workspace/plans/verified-1/rush", (route) =>
    route.fulfill({
      json: {
        ...rush,
        verified: false,
        status: "UNKNOWN",
        issues: [
          {
            code: "unknown_solver",
            path: "solver",
            message: "The rush solver is unavailable.",
          },
        ],
      },
    }),
  );
  await page.getByLabel("Saved portfolio ID").fill("saved");
  await page.getByRole("button", { name: "Open evidence" }).click();
  const submit = await enterOrder(page);
  await submit.click();
  const result = page.getByRole("region", { name: "Rush assessment" });
  await expect(result).toContainText("No date assessment available");
  await expect(result).toContainText("The rush solver is unavailable");
  await expect(result).toContainText("Displacement evidence unavailable");
  await expect(result).not.toContainText("MO-28");
  await expect(result).not.toContainText("Planned route finish");
  await expect(result).not.toContainText("No additional shop lateness");
});
