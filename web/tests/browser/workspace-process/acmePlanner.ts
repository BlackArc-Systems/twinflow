import type { Page } from "@playwright/test";
import { exampleProject, readExample, mockWorkspace } from "./mockApi";

/** The published Acme workspace and forecast contracts, with real route transitions. */
export async function acmePlanner(page: Page) {
  const project = exampleProject();
  const report = readExample("forecast");
  const compare = readExample("workspace").compare;
  const baseline = {
    id: "r-0112",
    project: project.id,
    project_label: project.label,
    request: "forecast",
    domain: "process",
    status: "completed",
    config_version: "c3",
    state_as_of: "2026-12-01",
    state_id: "s-2026-12-01",
    result: report,
  };
  const bodies: unknown[] = [];
  const queries: URLSearchParams[] = [];
  const saved: object[] = [];
  await mockWorkspace(page, {
    projects: [project],
    extra: async (route, method, path) => {
      if (path === "/operation-views") {
        if (method === "GET")
          await route.fulfill({ json: { rows: saved, before: null } });
        else {
          const row = { id: "late-work", ...route.request().postDataJSON() };
          saved.push(row);
          await route.fulfill({ status: 201, json: row });
        }
      } else if (method === "GET" && path === "/jobs") {
        const query = new URL(route.request().url()).searchParams;
        if (query.get("request") === "forecast") queries.push(query);
        await route.fulfill({
          json: query.get("request") === "forecast" ? [baseline] : [],
        });
      } else if (path === "/jobs/r-0112")
        await route.fulfill({ json: baseline });
      else if (method === "POST" && path === "/compare") {
        const body = route.request().postDataJSON();
        bodies.push(body);
        await route.fulfill({
          json: {
            ...compare,
            runs: compare.runs
              .filter((row: { id: string }) => body.ids.includes(row.id))
              .map((r: object) => ({ ...r, status: "completed" })),
            mismatches: [],
          },
        });
      } else return false;
      return true;
    },
  });
  return { project, bodies, queries, saved };
}
