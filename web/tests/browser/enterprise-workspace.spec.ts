import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";
const SNAPSHOT = new URL(
  "../../../examples/erp-import-sample/erp-snapshot.json",
  import.meta.url,
);

test("operators can validate an ERP snapshot and export its report", async ({
  page,
}) => {
  await page.goto(WEB);
  await expect(
    page.getByRole("heading", { name: "Operations overview" }),
  ).toBeVisible();
  await expect(page.getByText("Service online")).toBeVisible();
  await page.getByRole("link", { name: "Open integrations" }).click();
  await expect(page).toHaveURL(/\?page=integrations$/);
  await expect(
    page.getByRole("heading", { name: "Registered solvers" }),
  ).toBeVisible();

  await page.getByLabel("ERP snapshot JSON").setInputFiles({
    name: "erp-snapshot.json",
    mimeType: "application/json",
    buffer: await readFile(SNAPSHOT),
  });
  await page.getByRole("button", { name: "Validate snapshot" }).click();
  await expect(
    page.getByRole("heading", { name: "Provisional validation report" }),
  ).toBeVisible();
  await expect(page.getByText("Snapshot digest")).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Export report" }).click();
  expect((await download).suggestedFilename()).toBe("erp-validation.json");

  await page.getByLabel("ERP snapshot JSON").setInputFiles({
    name: "broken.json",
    mimeType: "application/json",
    buffer: Buffer.from("{"),
  });
  await expect(
    page.getByRole("heading", { name: "Provisional validation report" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Validate snapshot" }).click();
  await expect(page.getByRole("alert")).toHaveText(
    "The file contains invalid JSON.",
  );
});

test("agent credentials survive workspace navigation and authenticate contract downloads", async ({
  page,
}) => {
  let schemaToken: string | undefined;
  await page.route("**/api/health", async (route) => {
    if (route.request().headers().authorization === "Bearer browser-test") {
      await route.fulfill({ json: { status: "ok", mcp: "available" } });
    } else {
      await route.fulfill({
        status: 401,
        json: { detail: "Authentication required" },
      });
    }
  });
  await page.route("**/api/workspace/erp/schema", async (route) => {
    schemaToken = route.request().headers().authorization;
    await route.continue();
  });
  await page.goto(WEB);
  await page.getByRole("link", { name: "Sign in", exact: true }).click();
  await page.getByLabel("Service token").fill("browser-test");
  await page.getByRole("button", { name: "Connect workspace" }).click();
  await expect(
    page.getByRole("status").filter({ hasText: "Connected to the workspace." }),
  ).toHaveText("Connected to the workspace.");
  await page.getByRole("link", { name: "TwinFlow overview" }).click();
  await page.getByRole("link", { name: "Open integrations" }).click();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "ERP snapshot schema" }).click();
  expect((await download).suggestedFilename()).toBe("twinflow-erp.schema.json");
  expect(schemaToken).toBe("Bearer browser-test");
});

test("overview reports unavailable records and fits a phone viewport", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/workspace/jobs?limit=6&summary=true", (route) =>
    route.fulfill({ status: 503, json: { detail: "Unavailable" } }),
  );
  await page.goto(WEB);
  await expect(page.getByRole("alert")).toContainText(
    "Run history is unavailable.",
  );
  await expect(
    page.getByRole("link", { name: "Forecast completion dates" }),
  ).toHaveAttribute("href", "?page=new-run&request=forecast");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  const menu = page.getByRole("button", { name: "Workspace menu" });
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await menu.click();
  await expect(
    page.getByRole("button", { name: "Scheduling", exact: true }),
  ).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await expect(menu).toHaveAttribute("aria-expanded", "false");
});
