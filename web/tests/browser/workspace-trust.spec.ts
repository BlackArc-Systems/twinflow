import { acmePlanner } from "./workspace-process/acmePlanner";
import AxeBuilder from "@axe-core/playwright";
import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import {
  exampleProject,
  mockWorkspace,
  readExample,
  servedPortfolio,
} from "./workspace-process/mockApi";

const WEB = process.env.TWINFLOW_WEB ?? "http://127.0.0.1:5173";

test("draft and solver changes retire verified evidence, including delayed results", async ({
  page,
}) => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let count = 0;
  await page.route("**/api/workspace/schedules", async (route) => {
    const id = "plan-" + ++count;
    if (count === 2) await gate;
    await route.fulfill({
      json: {
        id,
        ...route.request().postDataJSON(),
        result: {
          verified: true,
          schedule: {
            status: "FEASIBLE",
            assignments: [
              { operation_id: "OP1", machine_id: "M1", start: 1, end: 2 },
            ],
          },
        },
      },
    });
  });
  await page.goto(WEB + "/?page=schedule");
  await page.getByText("Advanced · request JSON").click();
  const draft = page.getByLabel("Operations and resource windows");
  const solve = page.getByRole("button", { name: "Find schedule" });
  const csv = page.getByRole("button", { name: "Export schedule CSV" });
  await draft.fill('{"draft":1}');
  await solve.click();
  await expect(page.getByText("plan-1", { exact: true })).toBeVisible();
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    csv.click(),
  ]);
  expect(await readFile(await file.path(), "utf8")).toContain('"plan-1"');
  await draft.fill('{"draft":2}');
  await expect(csv).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Export JSON" })).toHaveCount(
    0,
  );
  const oldResponse = page.waitForResponse("**/api/workspace/schedules");
  await solve.click();
  await expect.poll(() => count).toBe(2);
  await page.getByLabel("Scheduling method").selectOption("ortools");
  release();
  await (await oldResponse).finished();
  await expect(csv).toHaveCount(0);
  await solve.click();
  await expect(page.getByText("plan-3", { exact: true })).toBeVisible();
  await page.getByLabel("Scheduling method").selectOption("baseline");
  await expect(csv).toHaveCount(0);
  await expect(page.getByText("A verified schedule is ready.")).toHaveCount(0);
});

test("freshness is explicit, and changing a rule invalidates the prior assessment", async ({
  page,
}) => {
  let body;
  await page.route("**/api/workspace/data/snapshots", async (route) => {
    body = route.request().postDataJSON();
    const status = body.freshness_rules.length ? "fresh" : "unconfigured";
    await route.fulfill({
      json: {
        known_at: body.known_at,
        ready: status === "fresh",
        freshness: { status, ready: status === "fresh" },
      },
    });
  });
  await page.goto(WEB + "/?page=data");
  const reconcile = page.getByRole("button", { name: "Reconcile snapshot" });
  await expect(page.getByLabel(/Known at/)).toHaveValue("");
  await reconcile.click();
  await expect(page.getByRole("status")).toContainText("Freshness unchecked");
  await page.getByLabel("Source ID").fill("shop");
  await expect(page.getByRole("status")).toHaveCount(0);
  await expect(reconcile).toBeDisabled();
  await page.getByLabel("Maximum age in hours").fill("0.5");
  await reconcile.click();
  await expect(page.getByRole("status")).toContainText(
    "Source data fresh. Ready.",
  );
  expect(body).toMatchObject({
    freshness_rules: [{ source: "shop", maximum_age_seconds: 1800 }],
  });
  await page.getByLabel(/Known at/).fill("2026-01-10T00:00:00Z");
  await expect(page.getByRole("status")).toHaveCount(0);
});

test("an experiment outside the newest 100 opens and exports by exact ID", async ({
  page,
}) => {
  const record = (id: string) => ({
    id,
    scenario_id: id,
    status: "failed",
    error: "Failure for " + id,
    seed: 7,
    reps: 12,
    result: null,
    created_at: "2026-01-01T00:00:00Z",
  });
  const recent = Array.from({ length: 100 }, (_, i) => record("recent-" + i));
  await page.route("**/api/workspace/scenarios", (route) =>
    route.fulfill({
      json: [
        { id: "recent-0", name: "Latest" },
        { id: "old-001", name: "Original" },
      ],
    }),
  );
  await page.route("**/api/workspace/jobs", (route) =>
    route.fulfill({ json: recent }),
  );
  await page.route("**/api/workspace/jobs/*", (route) => {
    const id = route.request().url().split("/").at(-1)!;
    return ["401", "403", "404", "410"].includes(id)
      ? route.fulfill({ status: Number(id), json: { detail: "unavailable" } })
      : route.fulfill({ json: record(id) });
  });
  await page.goto(WEB + "/?page=experiments&id=old-001");
  const evidence = page.getByRole("button", { name: "Evidence", exact: true });
  await expect(
    page.getByText("Failure for old-001", { exact: true }),
  ).toBeVisible();
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    evidence.click(),
  ]);
  expect(JSON.parse(await readFile(await file.path(), "utf8")).id).toBe(
    "old-001",
  );
  await page.getByRole("button", { name: /Latest/ }).click();
  await expect(page).toHaveURL(/id=recent-0$/);
  await expect(
    page.getByText("Failure for recent-0", { exact: true }),
  ).toBeVisible();
  await page.goBack();
  await expect(
    page.getByText("Failure for old-001", { exact: true }),
  ).toBeVisible();
  await page.goForward();
  await expect(
    page.getByText("Failure for recent-0", { exact: true }),
  ).toBeVisible();
  for (const [id, text] of [
    ["401", "Sign in to open"],
    ["403", "do not have access"],
    ["404", "missing or has expired"],
    ["410", "missing or has expired"],
  ]) {
    await page.goto(WEB + "/?page=experiments&id=" + id);
    await expect(page.getByRole("alert")).toContainText(text);
    await expect(evidence).toHaveCount(0);
  }
});

test("operational data reopens a site snapshot by exact ID", async ({
  page,
}) => {
  const snapshot = {
    snapshot_id: "snap-north",
    site_id: "north",
    known_at: "2026-01-01T00:00:00Z",
    ready: true,
    freshness: { status: "fresh", ready: true },
    entities: [{ entity_type: "order", entity_id: "north-order" }],
    source_batches: [
      {
        site_id: "north",
        source: "demo-erp",
        batch_id: "batch-1",
        mapping_revision: "north-v1",
        event_identities: [["north", "demo-erp", "order-created", "1"]],
      },
    ],
  };
  await page.route("**/api/workspace/data/snapshots", async (route) => {
    expect(route.request().postDataJSON()).toMatchObject({ site_id: "north" });
    await route.fulfill({ json: snapshot });
  });
  await page.route("**/api/workspace/data/snapshots/snap-north", (route) =>
    route.fulfill({ json: snapshot }),
  );
  await page.route("**/api/workspace/data/source-batches?**", (route) => {
    const query = new URL(route.request().url()).searchParams;
    expect(Object.fromEntries(query)).toEqual({
      site_id: "north",
      source: "demo-erp",
      batch_id: "batch-1",
    });
    return route.fulfill({
      json: {
        batch: {
          site_id: "north",
          source: "demo-erp",
          batch_id: "batch-1",
          mapping_revision: "north-v1",
          expected_cursor: null,
          next_cursor: "page-2",
        },
        inserted: 1,
        duplicates: 0,
        digest: "demo-batch-fingerprint",
      },
    });
  });
  await page.goto(WEB + "/?page=data");
  await page.getByLabel("Site ID").fill("north");
  await page.getByRole("button", { name: "Reconcile snapshot" }).click();
  await page.getByRole("link", { name: "Open saved snapshot" }).click();
  await expect(page).toHaveURL(/page=data&snapshot=snap-north$/);
  await page.reload();
  await expect(page.getByText(/north-order/)).toBeVisible();
  const batches = page.getByRole("region", { name: "Source batches" });
  await batches
    .getByText("north · demo-erp · batch-1", { exact: true })
    .click();
  await expect(batches.getByText(/Mapping north-v1/)).toBeVisible();
  await expect(batches.getByText("Start → page-2")).toBeVisible();
  await expect(batches.getByText("demo-batch-fingerprint")).toBeVisible();
});

test("Run it reuses the forecast inputs and confirms the exact change before sending", async ({
  page,
}) => {
  const forecast = readExample("forecast");
  const project = exampleProject();
  forecast.inputs.state.id = "s-2026-11-24";
  forecast.inputs.settings = { runs: 11, seed: 5, horizon_days: 42 };
  await mockWorkspace(page, {
    projects: [project],
    extra: async (route, method, path) => {
      if (path === "/jobs/old") {
        await route.fulfill({
          json: {
            id: "old",
            project: project.id,
            request: "forecast",
            domain: "process",
            status: "completed",
            result: forecast,
          },
        });
        return true;
      }
      if (method === "POST" && path.endsWith("/runs")) {
        await route.fulfill({ status: 409, json: { detail: "End of test" } });
        return true;
      }
      return false;
    },
  });
  await page.goto(WEB + "/?page=run-result&id=old");
  await page.getByRole("link", { name: "Run it", exact: true }).click();
  await expect(page).toHaveURL(/whatif=two-engineers&source=old/);
  await expect(
    page.getByRole("checkbox", { name: /Two engineers/ }),
  ).toBeChecked();
  await expect(
    page.getByRole("checkbox", { name: /bookkeeper/ }),
  ).not.toBeChecked();
  await expect(
    page.getByRole("complementary", { name: "Your run" }),
  ).toContainText("Two engineers");
  const request = page.waitForRequest("**/projects/*/runs");
  await page.getByRole("button", { name: "Run 2 runs" }).click();
  expect((await request).postDataJSON()).toMatchObject({
    request: "forecast",
    config_version: "c3",
    state: "s-2026-11-24",
    whatifs: [null, "two-engineers"],
    settings: forecast.inputs.settings,
  });
  project.whatifs = [];
  await page.reload();
  await expect(page.getByRole("alert")).toContainText("no longer available");
  await expect(page.getByRole("button", { name: /^Run \d/ })).toHaveCount(0);
});

test("operational readiness renders freshness and historical mode for a named site profile", async ({
  page,
}) => {
  await page.route("**/api/workspace/tool-contracts", (route) =>
    route.fulfill({
      json: {
        event_example: [],
        operational_profiles: [
          { site_id: "shop", id: "dispatch", revision: "v1" },
        ],
      },
    }),
  );
  let freshness: "missing" | "stale" | "fresh" = "missing";
  await page.route("**/api/workspace/data/snapshots", (route) => {
    const request = route.request().postDataJSON();
    expect(request).toMatchObject({
      site_id: "shop",
      decision_profile_id: "dispatch",
      freshness_rules: [],
    });
    const ready = freshness === "fresh";
    return route.fulfill({
      json: {
        site_id: "shop",
        known_at: request.known_at,
        status: request.historical ? "historical" : undefined,
        ready: ready && !request.historical,
        freshness: { status: freshness, ready },
      },
    });
  });
  await page.goto(WEB + "/?page=data");
  await page.getByLabel("Site ID").fill("shop");
  await page.getByLabel("Decision profile").selectOption("dispatch");
  const reconcile = page.getByRole("button", { name: "Reconcile snapshot" });
  await reconcile.click();
  await expect(page.getByRole("status")).toContainText("Source data missing.");
  freshness = "stale";
  await reconcile.click();
  await expect(page.getByRole("status")).toContainText("Source data stale.");
  freshness = "fresh";
  await reconcile.click();
  await expect(page.getByRole("status")).toContainText(
    "Source data fresh. Ready.",
  );
  await page.getByLabel(/Known at/).fill("2026-01-01T00:00:00Z");
  await reconcile.click();
  await expect(page.getByRole("status")).toContainText("Historical snapshot.");
  await expect(page.getByRole("status")).toContainText("Not ready.");
});

test("a legacy role link never opens unfiltered history", async ({ page }) => {
  const state = await mockWorkspace(page);
  await page.goto(WEB + "/?page=history&client=acme&role=cfo");
  await expect(page.getByRole("alert")).toContainText("older format");
  await expect(
    page.getByRole("link", { name: "Return to portfolio" }),
  ).toHaveAttribute("href", "?page=client&id=acme");
  expect(state.calls.some((call) => call.path === "/jobs")).toBe(false);
});

test("a token stays in this document for history, forecasts and protected downloads", async ({
  page,
  context,
}) => {
  const project = exampleProject();
  const run = {
    id: "sample",
    project: project.id,
    request: "forecast",
    domain: "process",
    created_at: "2026-01-01T00:00:00Z",
    sentence: "One forecast",
    status: "completed",
    result: readExample("forecast"),
  };
  const token = "Bearer temporary-token";
  let wrongType = false;
  await context.route("**/api/health", (route) =>
    route.request().headers().authorization === token
      ? route.fulfill({ json: { status: "ok" } })
      : route.fulfill({ status: 401, json: { detail: "Sign in" } }),
  );
  await mockWorkspace(page, {
    extra: async (route, method, path) => {
      if (path === "/api/health") {
        await route.fallback();
        return true;
      }
      if (route.request().headers().authorization !== token) {
        await route.fulfill({ status: 401, json: { detail: "Sign in" } });
        return true;
      }
      if (path === "/jobs") await route.fulfill({ json: [run] });
      else if (path === "/jobs/sample") await route.fulfill({ json: run });
      else if (path === "/jobs/sample/export")
        await route.fulfill(
          wrongType
            ? { contentType: "text/html", body: "<h1>Unexpected HTML</h1>" }
            : { json: run },
        );
      else if (path.endsWith("/download"))
        await route.fulfill({
          contentType: "application/zip",
          body: Buffer.from([80, 75, 3, 4]),
        });
      else if (path === "/clients/acme/portfolio")
        await route.fulfill({ json: servedPortfolio() });
      else if (path === "/clients/acme/portfolio/export")
        await route.fulfill({
          contentType: "text/html; charset=utf-8",
          body: "<h1>Acme</h1>",
        });
      else return false;
      return true;
    },
  });
  await page.goto(WEB + "/?page=integrations");
  await page.getByLabel("Service token").fill("temporary-token");
  await page.getByRole("button", { name: "Connect workspace" }).click();
  await expect(page.getByText("Service online")).toBeVisible();
  const nav = page.locator("#workspace-navigation");
  const file = async (label: string) => {
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: label, exact: true }).click(),
    ]);
    return {
      name: download.suggestedFilename(),
      bytes: await readFile(await download.path()),
    };
  };
  await nav.getByRole("button", { name: "Run history" }).click();
  await page.getByRole("link", { name: "Open", exact: true }).click();
  const evidence = await file("Export JSON");
  expect(evidence.name).toBe("experiment-sample.json");
  expect(JSON.parse(evidence.bytes.toString()).id).toBe("sample");
  wrongType = true;
  await page.getByRole("button", { name: "Export JSON" }).click();
  await expect(page.getByRole("alert")).toContainText(
    "file format did not match",
  );
  await page.getByRole("link", { name: "Run it", exact: true }).click();
  await expect(
    page.getByRole("checkbox", { name: /Two engineers/ }),
  ).toBeChecked();
  await nav.getByRole("button", { name: "Projects" }).click();
  await page
    .locator(".ws-pj-item")
    .filter({ hasText: "Blanket orders" })
    .first()
    .click();
  const folder = await file("Download the folder");
  expect(folder.name).toBe(project.id + ".zip");
  expect(folder.bytes).toEqual(Buffer.from([80, 75, 3, 4]));
  await page.getByRole("link", { name: /See all of Acme/ }).click();
  const portfolio = await file("Export HTML");
  expect(portfolio.name).toBe("acme-portfolio.html");
  expect(portfolio.bytes.toString()).toBe("<h1>Acme</h1>");
  expect(page.url()).not.toContain("temporary-token");
  const second = await context.newPage();
  await second.goto(page.url());
  await expect(
    second.getByRole("link", { name: "Sign in", exact: true }),
  ).toBeVisible();
  await second.close();
  await page.reload();
  await expect(
    page.getByRole("link", { name: "Sign in", exact: true }),
  ).toBeVisible();
});

test("a run retry reuses its request key and unsaved change until the inputs change", async ({
  page,
}) => {
  const bodies: Record<string, unknown>[] = [];
  let changes = 0;
  await mockWorkspace(page, {
    extra: async (route, method, path) => {
      if (method !== "POST") return false;
      if (path.endsWith("/whatifs")) {
        await route.fulfill({ json: { id: "unsaved-" + ++changes } });
        return true;
      }
      if (!path.endsWith("/runs")) return false;
      bodies.push(route.request().postDataJSON());
      await route.fulfill({
        status: 503,
        json: { detail: "Could not confirm request " + bodies.length },
      });
      return true;
    },
  });
  await page.goto(WEB + "/?page=new-run&project=acme-blanket-orders");
  await page.getByText("Change a number").click();
  const people = page.getByRole("textbox", {
    name: "New value for Engineers, people",
  });
  await people.fill("2");
  for (let i = 1; i <= 3; i++) {
    if (i === 3) await people.fill("4");
    await page.getByRole("button", { name: "Run 2 runs" }).click();
    await expect(page.getByRole("alert")).toContainText(
      "Could not confirm request " + i,
    );
  }
  expect(changes).toBe(2);
  expect(bodies[0]).toEqual(bodies[1]);
  expect(bodies[0].request_key).not.toBe(bodies[2].request_key);
});

test("Operations separates unavailable data from failed runs and links to the exact records", async ({
  page,
}) => {
  const project = exampleProject();
  let available = false;
  await mockWorkspace(page, {
    rows: [
      { ...project, problems: 1 },
      { ...project, id: "urgent", label: "Urgent", problems: 4 },
    ],
    extra: async (route, method, path) => {
      if (method !== "GET" || path !== "/jobs") return false;
      const filtered =
        new URL(route.request().url()).searchParams.get("status") === "failed";
      if (!filtered) await route.fulfill({ json: [] });
      else if (!available)
        await route.fulfill({ status: 503, json: { detail: "Offline" } });
      else
        await route.fulfill({
          json: [
            {
              id: "failure-7",
              project: project.id,
              project_label: project.label,
              created_at: "2026-12-01T13:10:00Z",
              status: "failed",
              problem: { words: "Missing step" },
            },
          ],
        });
      return true;
    },
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(WEB);
  const queue = page.getByRole("region", { name: "Needs attention" });
  await expect(queue.getByRole("alert")).toContainText(
    "Failed runs are unavailable.",
  );
  await expect(queue.getByRole("listitem").first()).toContainText("Urgent");
  await expect(
    queue.getByRole("link", { name: "Review inputs" }).first(),
  ).toHaveAttribute("href", "?page=projects&id=urgent");
  await queue.getByRole("button", { name: "Failed runs", exact: true }).click();
  await expect(page).toHaveURL(/queue=runs/);
  await expect(queue.getByRole("listitem")).toHaveCount(0);
  await expect(queue).not.toContainText("No failed runs found.");
  available = true;
  await queue.getByRole("button", { name: "Retry failed runs" }).click();
  await expect(
    queue.getByRole("link", { name: "Inspect run" }),
  ).toHaveAttribute("href", "?page=run-result&id=failure-7");
  await expect(
    queue.getByRole("link", { name: "View all failed runs" }),
  ).toHaveAttribute("href", "?page=history&status=failed");
  await expect(queue).toContainText("Missing step");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.reload();
  await expect(
    queue.getByRole("button", { name: "Failed runs", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(queue.getByRole("listitem")).toHaveCount(1);
});

test("a partial portfolio refresh keeps the accepted runs visible and explains refusals", async ({
  page,
}) => {
  await mockWorkspace(page, {
    extra: async (route, method, path) => {
      if (path === "/clients/acme/portfolio")
        await route.fulfill({ json: servedPortfolio() });
      else if (method === "POST" && path.endsWith("/refresh"))
        await route.fulfill({
          json: {
            group: "g-refresh",
            jobs: [{ id: "a", status: "queued" }],
            refused: [
              {
                project: "b",
                label: "Invoice review",
                detail: "Queue is full.",
              },
            ],
          },
        });
      else if (path === "/jobs/a")
        await route.fulfill({ json: { id: "a", status: "running" } });
      else return false;
      return true;
    },
  });
  await page.goto(WEB + "/?page=client&id=acme");
  await page
    .getByRole("button", { name: "Run the 2 out of date again" })
    .click();
  await expect(
    page.getByRole("progressbar", { name: "Runs done" }),
  ).toHaveAttribute("aria-valuemax", "1");
  await expect(page.getByText(/1 accepted, 1 could not start/)).toContainText(
    "Invoice review — Queue is full.",
  );
});

test("the native valve-cell forecast opens real jobs and preserves its source in a what-if", async ({
  page,
  request,
}) => {
  const root = WEB + "/api/workspace";
  const form = new FormData();
  form.set("name", "Valve cell forecast");
  for (const path of [
    "state.yaml",
    "process.json",
    "twin.yaml",
    "data/open-work-orders.csv",
    "whatifs/mill-down.yaml",
  ]) {
    const content = await readFile(
      new URL(
        "../../../examples/process-twin/valve-cell/" + path,
        import.meta.url,
      ),
    );
    form.append("paths", path);
    form.append("files", new Blob([content]), path.split("/").pop());
  }
  const created = await request.post(root + "/projects", { multipart: form });
  expect(created.ok(), await created.text()).toBeTruthy();
  const id = (await created.json()).id;
  const url = root + "/projects/" + id;
  const imported = await request.post(url + "/import", { data: {} });
  expect(imported.ok(), await imported.text()).toBeTruthy();
  const project = await (await request.get(url)).json();
  const state = project.states[0].id;
  const settings = { runs: 2, seed: 3, horizon_days: 35 };
  const started = await request.post(url + "/runs", {
    data: {
      request: "forecast",
      state,
      settings,
      whatifs: [null],
      request_key: crypto.randomUUID(),
    },
  });
  expect(started.ok(), await started.text()).toBeTruthy();
  const job = (await started.json()).jobs[0].id;
  await expect
    .poll(
      async () =>
        (await (await request.get(root + "/jobs/" + job)).json()).status,
      { timeout: 15000 },
    )
    .toBe("completed");
  await page.goto(WEB + "/?page=overview&project=" + id + "&queue=risks");
  await page.getByRole("link", { name: "Source run " + job }).click();
  await expect(page).toHaveURL(new RegExp("page=run-result&id=" + job));

  await expect(
    page.getByRole("table", { name: /Forecast for/ }).first(),
  ).toContainText("WO-5512", { timeout: 15000 });
  await page.getByRole("link", { name: "Run it", exact: true }).first().click();
  await expect(
    page.getByRole("checkbox", { name: /mill is down/i }),
  ).toBeChecked();
  const response = page.waitForResponse("**/projects/*/runs");
  await page.getByRole("button", { name: "Run 2 runs" }).click();
  const submitted = await response;
  expect(submitted.ok(), await submitted.text()).toBeTruthy();
  expect(submitted.request().postDataJSON()).toMatchObject({
    state,
    settings,
    config_version: project.imported.config_version,
    source_run_id: job,
    whatifs: [null, "mill-down"],
  });
  const candidate = (await submitted.json()).jobs[1];
  expect(candidate.whatif.id).toBe("mill-down");
  await expect
    .poll(
      async () =>
        (await (await request.get(root + "/jobs/" + candidate.id)).json())
          .status,
    )
    .toBe("completed");
});

test("planner follows a saved forecast exception through its constraint, comparison, unrun change and stale revision", async ({
  page,
}) => {
  const { project, bodies, queries, saved } = await acmePlanner(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(WEB);
  await page.getByLabel("Project scope").selectOption(project.id);
  await page.getByRole("button", { name: "Forecast risks" }).click();
  const viewButton = page.getByRole("button", {
    name: "Saved views",
    exact: true,
  });
  await viewButton.click();
  await page.getByLabel("View name").fill("Late work");
  await page.getByRole("button", { name: "Save view", exact: true }).click();
  await expect(
    page.getByRole("link", { name: "Open Late work" }),
  ).toBeVisible();
  expect(saved[0]).toMatchObject({
    name: "Late work",
    queue: "risks",
    project: project.id,
  });
  await viewButton.click();
  const queue = page.getByRole("region", { name: "Needs attention" });
  await expect(queue.getByRole("listitem").first()).toContainText(
    "86% late risk",
  );
  expect(Object.fromEntries(queries[0])).toMatchObject({
    project: project.id,
    request: "forecast",
    whatif: "none",
    status: "completed",
    limit: "1",
    summary: "true",
  });
  await queue.getByRole("link", { name: "Inspect BO-1044" }).click();
  await expect(
    page.getByRole("region", { name: "Order evidence" }),
  ).toContainText("Post the payment");
  await expect(page).toHaveURL(/baseline=r-0112&order=BO-1044/);
  await page.reload();
  const order = page.getByRole("region", { name: "Order evidence" });
  await expect(order).toContainText(
    "Due 2026-12-22 · P50 2026-12-29 · P90 2027-01-06",
  );
  await expect(order).toContainText("Post the payment · CFO");
  await expect(order).toContainText("out Dec 8 to 12");
  const axe = await new AxeBuilder({ page })
    .include("main")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(axe.violations.map((v) => [v.id, v.nodes[0]?.target])).toEqual([]);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await order.getByRole("link", { name: /Compare The bookkeeper/ }).click();
  await expect(page.getByRole("row", { name: /BO-1044/ })).toContainText(
    "On time",
  );
  await expect(
    page.getByRole("link", { name: "Run r-0113", exact: true }),
  ).toHaveAttribute("href", "?page=run-result&id=r-0113");
  expect(bodies[0]).toEqual({ ids: ["r-0112", "r-0113"], baseline: "r-0112" });
  await expect(page.getByText(/Process runs cannot be used/)).toBeVisible();
  await page.goBack();
  await order.getByRole("link", { name: /Test Two engineers/ }).click();
  await expect(
    page.getByRole("checkbox", { name: /Two engineers/ }),
  ).toBeChecked();
  await page.goBack();
  project.imported.config_version = "c4";
  await page.reload();
  await expect(queue.getByRole("alert")).toContainText("Historical forecast");
  await expect(
    order.getByRole("link", { name: /Test Two engineers/ }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Workspace menu" }).click();
  await page
    .getByRole("navigation", { name: "Evidence" })
    .getByRole("button", { name: "Run history" })
    .click();
  await expect(page).toHaveURL(/page=history&project=acme-blanket-orders/);
  await page.goBack();
  await page.getByLabel("Project scope").selectOption("");
  await page.reload();
  await viewButton.click();
  await page.getByRole("link", { name: "Open Late work" }).click();
  await expect(page.getByLabel("Project scope")).toHaveValue(project.id);
  await expect(
    page.getByRole("button", { name: "Forecast risks" }),
  ).toHaveAttribute("aria-pressed", "true");
});

test("a denied approval cannot lead to a dry-run delivery", async ({
  page,
}) => {
  await page.route("**/api/workspace/proposals", (route) =>
    route.fulfill({
      json: [
        {
          id: "denied",
          proposal: {
            action_json: '{"type":"reschedule"}',
            digest: "exact",
            result_id: "old-evidence",
            expected_operational_revision: "r1",
          },
        },
      ],
    }),
  );
  await page.route("**/api/workspace/proposals/denied/approve", (route) =>
    route.fulfill({
      status: 403,
      json: { detail: "The admin scope is required for this action" },
    }),
  );
  await page.goto(WEB + "/?page=actions");
  await page.getByLabel("Reviewer label").fill("Read only");
  await page.getByRole("button", { name: "Approve this dry run" }).click();
  await expect(page.getByRole("alert")).toContainText(
    "The admin scope is required",
  );
  await expect(
    page.getByRole("button", { name: "Deliver dry run" }),
  ).toHaveCount(0);
});

test("scheduling requirements flag unsupported features before dispatch", async ({
  page,
}) => {
  await page.goto(WEB + "/?page=schedule");
  await page.getByRole("button", { name: "Load example" }).click();
  await page.getByText("Advanced · request JSON").click();
  const draft = page.getByLabel("Operations and resource windows");
  const request = JSON.parse(await draft.inputValue());
  request.problem.jobs[0].operations[0].shift_crossing = "finish_unattended";
  await draft.fill(JSON.stringify(request));
  await page.getByLabel("Scheduling method").selectOption("ortools");
  await page.getByRole("button", { name: "Check requirements" }).click();
  await expect(
    page.getByText(/does not support feature unattended/),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Find schedule" }),
  ).toBeDisabled();
  await page.getByLabel("Scheduling method").selectOption("baseline");
  await page.getByRole("button", { name: "Check requirements" }).click();
  await expect(
    page.getByText(/The solver supports the required features/),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Find schedule" }),
  ).toBeEnabled();
});

test("keyboard schedule edits preserve dependencies, require fresh verification and export the assigned resource", async ({
  page,
}) => {
  await page.goto(WEB + "/?page=schedule");
  const load = page.getByRole("button", { name: "Load example" });
  await expect(load).toBeEnabled();
  await load.press("Enter");
  const inspector = page.getByRole("region", { name: "Operation details" });
  await page
    .getByRole("button", { name: "assemble", exact: true })
    .press("Enter");
  await expect(inspector).toContainText("Predecessors · cut");
  await page.getByRole("button", { name: "cut", exact: true }).press("Enter");
  const pin = page.getByLabel("Pin to qualified machine");
  await pin.pressSequentially("machine-2");
  await expect(pin).toHaveValue("machine-2");
  const solve = page.getByRole("button", { name: "Find schedule" });
  await solve.press("Enter");
  const table = page.getByRole("table", { name: "Schedule assignments" });
  await expect(table.getByRole("row", { name: /cut/ })).toContainText(
    "machine-2",
  );
  const csv = page.getByRole("button", { name: "Export schedule CSV" });
  const axe = await new AxeBuilder({ page })
    .include("main")
    .withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(axe.violations.map((v) => [v.id, v.nodes[0]?.target])).toEqual([]);
  const [file] = await Promise.all([
    page.waitForEvent("download"),
    csv.press("Enter"),
  ]);
  expect(await readFile(await file.path(), "utf8")).toContain(
    '"cut","machine-2"',
  );
  await page.getByLabel("Ready (s)").fill("22");
  await expect(inspector.getByRole("alert")).toContainText(
    "cannot finish on time",
  );
  await expect(csv).toHaveCount(0);
  await page.getByRole("button", { name: "Undo edit" }).press("Enter");
  await expect(page.getByLabel("Ready (s)")).toHaveValue("0");
  await expect(csv).toHaveCount(0);
  await page.getByLabel("Select cut").press("Space");
  await page.getByLabel("Selected only").press("Space");
  await expect(
    page.getByRole("button", { name: "assemble", exact: true }),
  ).toHaveCount(0);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
});
