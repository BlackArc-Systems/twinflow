// W1: the TWIN nav group and its routes (DESIGN.md workspace-process section 3).
import { expect, test } from "@playwright/test";
import { exampleProject, mockWorkspace, servedPortfolio } from "./mockApi";
import { mockSetup, SPRING, springProject } from "./mockSetup";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

// page URL, the region the page renders, the nav item that lights up
const ROUTES: [string, string, string][] = [
  ["?page=projects", "Projects", "Projects"],
  ["?page=new-run&project=acme-blanket-orders", "New run", "New run"],
  ["?page=history", "Run history", "Run history"],
  ["?page=compare&ids=r-0112,r-0113&base=r-0112", "Compare", "Compare"],
  ["?page=run-result&id=r-0116", "One run", "Run history"],
  [`?page=setup&project=${SPRING}`, "Setup editor", "Projects"],
  ["?page=client&id=acme", "Client portfolio", "Projects"],
];

test.beforeEach(async ({ page }) => {
  const setup = mockSetup();
  await mockWorkspace(page, {
    projects: [exampleProject(), springProject()],
    extra: async (route, method, path) => {
      if (method === "GET" && path === "/clients/acme/portfolio") {
        await route.fulfill({ json: servedPortfolio() });
        return true;
      }
      return setup.handle(route, method, path);
    },
  });
});

for (const [url, region, nav] of ROUTES)
  test(`${url} renders and lights up ${nav}`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(`${WEB}/${url}`);
    await expect(page.getByRole("region", { name: region })).toBeVisible();
    const twin = page.locator("#workspace-navigation");
    await expect(
      twin.getByRole("button", { name: new RegExp(`^${nav}`) }),
    ).toHaveAttribute("aria-current", "page");
    await expect(twin.locator('[aria-current="page"]')).toHaveCount(1);
    expect(errors).toEqual([]);
  });

test("five labeled workspace groups expose current tasks and reports", async ({
  page,
}) => {
  await page.goto(WEB);
  const rail = page.locator("#workspace-navigation");
  await expect(rail.getByRole("navigation")).toHaveCount(5);
  await expect(rail.locator(".ws-nav-label")).toHaveText([
    "Operations",
    "Plan",
    "Scenarios",
    "Evidence",
    "Data & administration",
  ]);
  await expect(
    rail.getByRole("navigation", { name: "Operations" }).getByRole("button"),
  ).toHaveText(["Overview", "Projects"]);
  await expect(
    rail.getByRole("navigation", { name: "Scenarios" }).getByRole("button"),
  ).toHaveText(["New run", "Compare", "Scenario library", "Build a twin"]);
  const evidence = rail.getByRole("navigation", { name: "Evidence" });
  await evidence.getByText("Decision reports").press("Enter");
  await expect(
    evidence.getByRole("button", { name: "Project checks", exact: true }),
  ).toBeVisible();
  await expect(
    rail.getByRole("button", { name: "Experiments", exact: true }),
  ).toHaveCount(0);
});

test("nav buttons and the back button move between pages", async ({ page }) => {
  await page.goto(`${WEB}/?page=projects`);
  const twin = page.locator("#workspace-navigation");
  await twin.getByRole("button", { name: /Run history/ }).click();
  await expect(page).toHaveURL(/\?page=history$/);
  await expect(page.getByRole("region", { name: "Run history" })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\?page=projects$/);
  await expect(page.getByRole("region", { name: "Projects" })).toBeVisible();
});

test("the old Experiments URL goes to Run history", async ({ page }) => {
  await page.goto(`${WEB}/?page=experiments`);
  await expect(page).toHaveURL(/\?page=history$/);
  await expect(page.getByRole("region", { name: "Run history" })).toBeVisible();
});

test("the sidebar is an icon rail under 1100 on TWIN pages", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1080, height: 900 });
  await page.goto(`${WEB}/?page=projects`);
  const width = async () =>
    (await page.locator(".ws-sidebar").boundingBox())?.width ?? 0;
  expect(await width()).toBe(72);
  await page.setViewportSize({ width: 1280, height: 900 });
  expect(await width()).toBeGreaterThan(200);
});
