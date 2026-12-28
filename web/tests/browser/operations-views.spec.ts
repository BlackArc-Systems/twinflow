import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

test("named views survive reload and can be removed without losing the open filter", async ({
  page,
}) => {
  const name = "Failed runs " + crypto.randomUUID().slice(0, 6);
  await page.goto(WEB + "/?page=overview&queue=runs");
  const toggle = page.getByRole("button", { name: "Saved views", exact: true });
  await toggle.click();
  const label = page.getByLabel("View name");
  await label.fill(name);
  await label.press("Enter");
  const link = page.getByRole("link", { name: "Open " + name });
  await expect(link).toBeVisible();
  await label.fill(name);
  await label.press("Enter");
  await expect(
    page.getByRole("region", { name: "Your saved views" }).getByRole("alert"),
  ).toContainText("different view name");
  await page.goto(WEB);
  await toggle.click();
  await link.click();
  await expect(page).toHaveURL(/queue=runs/);
  await page.getByRole("button", { name: "Remove " + name }).click();
  await page.getByRole("button", { name: "Confirm removal" }).click();
  await expect(link).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Failed runs" }),
  ).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await toggle.click();
  await expect(page.getByLabel("View name")).toBeVisible();
  await expect(link).toHaveCount(0);
});

test("reflow at 320 CSS pixels preserves keyboard navigation and honors reduced motion", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 720 });
  await page.emulateMedia({ reducedMotion: "reduce", colorScheme: "dark" });
  await page.goto(WEB);
  const menu = page.getByRole("button", { name: "Workspace menu" });
  await expect(menu).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(menu).toBeFocused();
  await page.keyboard.press("Enter");
  await page.keyboard.press("Tab");
  const overview = page
    .getByRole("navigation", { name: "Operations" })
    .getByRole("button", { name: "Overview" });
  await expect(overview).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(
    page.getByRole("link", { name: "Workspace help" }),
  ).toBeFocused();
  await page.getByRole("button", { name: "Saved views" }).press("Enter");
  await page.getByLabel("View name").fill("Draft");
  await expect(
    page.getByRole("group", { name: "Filter exceptions" }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  expect(
    await page.evaluate(
      () =>
        document.getAnimations().filter((a) => a.playState === "running")
          .length,
    ),
  ).toBe(0);
  const axe = await new AxeBuilder({ page })
    .include("main")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(axe.violations.map((v) => [v.id, v.nodes[0]?.target])).toEqual([]);
});
