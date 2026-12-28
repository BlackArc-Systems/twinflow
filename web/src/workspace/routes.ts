// Workspace routing: `?page=<page>&...` (DESIGN.md workspace-process, URL table).
// Any page can link to another with `navigate("compare", { ids, base })` or build an href
// with `routeHref(...)`. WorkspaceApp listens for the "tf-route" event and the back button.

/** Run history filters, kept in the URL (BUILD-PLAN W8). */
export const historyFilterNames = [
  "client",
  "role",
  "project",
  "request",
  "as_of",
  "whatif",
  "status",
  "domain",
] as const;
export type HistoryFilters = Partial<
  Record<(typeof historyFilterNames)[number], string>
>;

/** The params of each TWIN page. Other pages take `{ [name]: string }`. */
export type RouteParams = {
  overview: {
    project?: string;
    queue?: string;
    order?: string;
    offset?: string;
    baseline?: string;
    scenario?: string;
  };
  actions: { id?: string };
  library: { scenario?: string };
  experiments: { id: string };
  schedule: {};
  build: {};
  integrations: { portfolio?: string };
  data: {
    snapshot?: string;
    demand?: string;
    calibration?: string;
    tab?: "demand";
  };
  help: {};
  projects: { id?: string };
  "new-run": {
    project?: string;
    request?: "forecast";
    whatif?: string;
    source?: string;
  };
  history: HistoryFilters;
  compare: { ids?: string[]; base?: string };
  "run-result": { id: string; order?: string; scenario?: string };
  setup: { project: string; view?: "form" | "file" };
  client: { id: string };
};

export type WorkspacePage = keyof RouteParams;

type AnyParams = Record<string, string | string[] | undefined>;

export const ROUTE_EVENT = "tf-route";

type PageParams<P extends string> = P extends WorkspacePage
  ? RouteParams[P]
  : AnyParams;
export function routeHref<P extends string>(
  page: P,
  params?: PageParams<P>,
): string;
export function routeHref(page: string, params: object = {}): string {
  let href = `?page=${encodeURIComponent(page)}`;
  for (const [name, value] of Object.entries(params as AnyParams)) {
    if (value === undefined || value === "") continue;
    if (Array.isArray(value)) {
      if (!value.length) continue;
      href += `&${name}=${value.map(encodeURIComponent).join(",")}`;
    } else href += `&${name}=${encodeURIComponent(value)}`;
  }
  return href;
}

/** Go to a page. Pushes the URL so the back button works. */
export function navigate<P extends string>(
  page: P,
  params?: PageParams<P>,
  options?: { replace?: boolean },
): void;
export function navigate(
  page: string,
  params: object = {},
  options: { replace?: boolean } = {},
): void {
  const href = routeHref(page, params as AnyParams);
  if (options.replace) history.replaceState(null, "", href);
  else history.pushState(null, "", href);
  window.scrollTo({ top: 0 });
  window.dispatchEvent(new Event(ROUTE_EVENT));
}

export type Route = { page: string; params: Record<string, string> };

const legacyPages = new Map([
  ["agents", "integrations"],
  ["experiments", "history"],
]);

export function readRoute(search: string): Route {
  const query = new URLSearchParams(search);
  const params: Record<string, string> = {};
  for (const [name, value] of query) if (name !== "page") params[name] = value;
  const page = query.get("page") || "overview";
  const migrated =
    page === "experiments" && params.id
      ? page
      : (legacyPages.get(page) ?? page);
  return { page: migrated, params };
}

/** Replace old URLs without a second history entry, including browser Back. */
export function currentRoute(): Route {
  const route = readRoute(location.search);
  const query = new URLSearchParams(location.search);
  if (query.get("page") && query.get("page") !== route.page) {
    history.replaceState(
      null,
      "",
      routeHref(route.page, route.params) + location.hash,
    );
  }
  return route;
}

/** `ids=a,b,c&base=a` → the runs to compare and the one to compare with. */
export function compareRoute(params: Record<string, string>): {
  ids: string[];
  base: string | null;
} {
  const ids = (params.ids ?? "").split(",").filter(Boolean);
  const base = params.base && ids.includes(params.base) ? params.base : null;
  return { ids, base };
}
