import type {
  LiveMeta,
  LiveRunRequest,
  LiveRunResponse,
  Portfolio,
  Takeaway,
} from "../../process/types";
import type { HistoryFilters } from "../routes";

import { authHeaders, filePath, readJson, send } from "./transport";
// ---------------------------------------------------------------------------------------
// TF-007 workspace process screens: types and clients of API-NEEDS.md section B.
// Base /api/workspace. Every sentence a screen shows comes from these payloads.
// ---------------------------------------------------------------------------------------

export type Question = "forecast" | "analysis" | "improve";
export type SetupKind = string; // resource kind: "staff", "machine", "agent", ...

/** B.7: the client a project belongs to (the canvas `client` field). */
export interface ClientRef {
  id: string;
  label: string;
}

/** B.1 `GET /projects`. */
export interface ProjectRow {
  id: string;
  label: string;
  process_type: string;
  status: "empty" | "checking" | "needs_fixes" | "ready" | "imported";
  problems: number;
  warnings: number;
  files: number;
  state_as_of: string | null;
  runs: number;
  last_run: string | null;
  client?: ClientRef | null;
}

export interface ProjectFile {
  path: string;
  kind: "config" | "canvas" | "state" | "table" | "whatif" | "other";
  table?: "open_jobs" | "labor" | "resources" | "calendar_exceptions";
  status: "ok" | "warn" | "problem";
  facts: string;
  changed: boolean;
  size: number;
}

export interface ProjectIssue {
  level: "problem" | "warning";
  file: string;
  row?: number;
  column?: string;
  path?: string;
  words: string;
  fix: string;
  peek?: {
    columns: string[];
    rows: { row: number; cells: string[] }[];
    bad_column: string;
  };
}

export interface ProjectState {
  id: string;
  as_of: string;
  open_jobs: number;
  words: string;
  newest?: boolean;
}

export interface WhatIf {
  id: string;
  label: string;
  does: string;
  kind:
    "quality" | "downtime" | "labor" | "timing" | "volume" | "rush" | "mixed";
  file: string | null;
}

export interface KeyNumber {
  path: string;
  label: string;
  what: string;
  value: number | [number, number, number];
  unit: "people" | "hours" | "dollars" | "share" | "minutes" | "days";
  min?: number;
  max?: number;
  guess?: boolean;
  key: boolean;
}

/** B.1 `GET /projects/{id}`. Note: `files` here is the list; the row's count is `ProjectRow.files`. */
export interface Project extends Omit<ProjectRow, "files"> {
  unit: string;
  units: string;
  imported: null | {
    config_version: string;
    label: string;
    at: string;
    scenario_id: string;
  };
  changed_since_import: number;
  /** The label the next import makes when the setup changed ("Setup 4"); from the server. */
  next_setup: string;
  files: ProjectFile[];
  issues: ProjectIssue[];
  states: ProjectState[];
  whatifs: WhatIf[];
  key_numbers: { group: string; rows: KeyNumber[] }[];
  suggested: {
    runs: number;
    seed: number;
    horizon_days: number;
    seconds_per_run: number;
  };
}

/** B.1 `GET /projects/{id}/files/{path}?preview=20`. */
export interface FilePreview {
  kind: string;
  text?: string;
  columns?: string[];
  rows?: unknown[][];
  total_rows?: number;
}

/** B.2 `POST /projects/{id}/whatifs`. */
export interface WhatIfDraft {
  label: string;
  changes: { path: string; value: unknown }[];
  save: boolean;
}

export interface WhatIfConflict {
  path: string;
  label: string;
  words: string;
  winner: string;
}

/** B.2 `POST /projects/{id}/runs`. */
export interface RunRequest {
  request: Question;
  state: string | null;
  whatifs: (string | null)[];
  stack?: boolean;
  config_version?: string;
  source_run_id?: string;
  settings: { runs: number; seed: number; horizon_days?: number };
  request_key: string;
}

export type RunWhatIf = {
  id: string;
  label: string;
  parts?: { id: string; label: string }[];
};

/** B.3 one row of Run history. */
export interface RunRow {
  id: string;
  group: string | null;
  project: string | null;
  project_label: string | null;
  domain: string;
  request: Question | null;
  state_as_of: string | null;
  state_id?: string | null;
  whatif: RunWhatIf | null;
  config_version: string | null;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  progress: number | null;
  created_at: string;
  finished_at: string | null;
  sentence: string;
  level: string | null;
  problem: null | {
    words: string;
    fix: string;
    file?: string;
    row?: number;
    column?: string;
  };
  runs: number;
  seed: number;
}

/** B.2 a run group; each job in the one-job shape (`progress` is `{done, of, eta_seconds}`). */
export interface RunGroup {
  group: string;
  jobs: RunJob[];
}

export interface RefreshGroup extends RunGroup {
  refused: { project: string; label: string; detail: string }[];
}

/** B.3 filters. `as_of=none` is "a normal month", `whatif=none` is no change. */
export interface RunFilters extends HistoryFilters {
  limit?: number;
  before?: string;
}

export interface RunFacets {
  projects: { id: string; label: string }[];
  as_of: (string | null)[];
  whatifs: { id: string; label: string }[];
}

/** B.2 / B.5 `GET /jobs/{id}`: the job, its progress, and the results contract. */
export interface RunJob<R = unknown> extends Omit<RunRow, "progress"> {
  progress: { done: number; of: number; eta_seconds: number | null } | null;
  result: R | null;
}

/** B.4 `POST /compare`. */
export interface Compare {
  baseline: string;
  unit: string;
  units: string;
  runs: {
    id: string;
    label: string;
    request: string;
    state_as_of: string | null;
    whatif: string | null;
    config_version: string;
    runs: number;
    seed: number;
    status: string;
  }[];
  headline: string;
  sentence: string;
  mismatches: {
    id:
      "project" | "state" | "config" | "request" | "runs" | "seed" | "horizon";
    tone: "block" | "warn" | "info";
    runs: string[];
    title: string;
    words: string;
    fix: string | null;
    rerun: null | { run: string; body: object };
  }[];
  metrics: {
    id: string;
    label: string;
    unit: "count" | "dollars" | "days" | "date" | "weeks" | "share";
    better: "higher" | "lower";
    chart: boolean;
    values: Record<string, number | null>;
    dates?: Record<string, string>;
    of?: Record<string, number>;
    who?: Record<string, string>;
    low?: Record<string, number>;
    high?: Record<string, number>;
    missing?: string;
    question?: string;
    takeaway?: string;
  }[];
  jobs:
    | null
    | { id: string; label: string; status: Record<string, string | null> }[];
  jobs_same: number;
  jobs_takeaway: Takeaway | null;
}

/** B.6 setup editor. */
export interface Field {
  path: string;
  label: string;
  value: number | string | [number, number, number];
  unit: string;
  was?: unknown;
  guess?: boolean;
  locked?: boolean;
  problem?: string;
  min?: number;
  max?: number;
  choices?: { id: string; label: string }[];
}
export interface Change {
  path: string;
  group: string;
  words: string;
  file: string;
  line: number;
  problem?: boolean;
}
export interface Issue {
  level: "problem" | "warning";
  group: string;
  file: string;
  line: number;
  path: string;
  words: string;
  fix: string;
}
export interface SetupVersion {
  version: string;
  label: string;
  saved_at: string;
  note: string;
  runs: number;
  current?: boolean;
}
export interface SetupModel {
  project: { id: string; label: string; unit: string };
  based_on: SetupVersion;
  next_label: string;
  has_draft: boolean;
  parse_ok: boolean;
  groups: {
    id: "roles" | "machines" | "helpers";
    label: string;
    can_add: SetupKind[];
    items: {
      id: string;
      label: string;
      kind: SetupKind;
      used_by: string;
      source?: string;
      fields: Field[];
    }[];
  }[];
  steps: {
    id: string;
    label: string;
    who: string;
    who_kind: SetupKind;
    who_was?: string;
    can_use: { id: string; label: string; kind: SetupKind; warn?: string }[];
    locked?: string;
    with?: string;
    batch?: number;
    touch: [number, number, number];
    wait_days: number;
    fpy: number;
    problems?: Record<string, string>;
  }[];
  /** All the steps, when `steps` holds only the first ones (the design example). */
  steps_total?: number;
  settings: Field[];
  tables: {
    path: string;
    table: string;
    feeds: "setup" | "state";
    facts: string;
  }[];
  diff: Change[];
  issues: Issue[];
  files: {
    path: string;
    text: string;
    marks: { line: number; sign: "+" | "-" | "!"; text?: string }[];
  }[];
}
export interface SetupDraftEdit {
  changes?: { path: string; value: unknown }[];
  files?: Record<string, string>;
  add?: { kind: SetupKind; id: string; label: string }[];
  remove?: string[];
  undo?: string[];
}

/** B.7 clients and the served portfolio (all additions optional). */
export interface ClientRow {
  id: string;
  label: string;
  projects: number;
}
export type WorkspacePortfolio = Portfolio & {
  client?: {
    id: string;
    label: string;
    projects: number;
    ran: number;
    failed: number;
    stale: number;
    missing: number;
    made_from: string;
  };
  refresh?: null | { done: number; of: number };
};

const enc = encodeURIComponent;
const sendJson = <T>(method: string, path: string, body?: unknown) =>
  send<T>(path, {
    method,
    ...(body === undefined
      ? {}
      : {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
  });
const query = (params: object) => {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(params))
    if (value !== undefined && value !== null && value !== "")
      search.set(name, String(value));
  const text = search.toString();
  return text ? `?${text}` : "";
};
const filesForm = (files: { path: string; file: Blob }[], name: string) => {
  const form = new FormData();
  form.set("name", name);
  for (const { path, file } of files) {
    form.append("files", file, path.split("/").pop());
    form.append("paths", path);
  }
  return form;
};

export const projectsApi = {
  list: () => sendJson<ProjectRow[]>("GET", "/projects"),
  get: (id: string) => sendJson<Project>("GET", `/projects/${enc(id)}`),
  /** A new project from files; each `path` is relative, like "acme/data/labor.csv". */
  upload: (files: { path: string; file: Blob }[], name = "") =>
    send<Project>("/projects", {
      method: "POST",
      body: filesForm(files, name),
    }),
  uploadZip: (zip: Blob, name = "") => {
    const form = new FormData();
    form.set("name", name);
    form.set("archive", zip, "project.zip");
    return send<Project>("/projects", { method: "POST", body: form });
  },
  /** Replace or add one file. */
  putFile: (id: string, path: string, content: Blob | string) =>
    send<Project>(`/projects/${enc(id)}/files/${filePath(path)}`, {
      method: "PUT",
      body: content,
    }),
  deleteFile: (id: string, path: string) =>
    sendJson<Project>("DELETE", `/projects/${enc(id)}/files/${filePath(path)}`),
  preview: (id: string, path: string, rows = 20) =>
    sendJson<FilePreview>(
      "GET",
      `/projects/${enc(id)}/files/${filePath(path)}?preview=${rows}`,
    ),
  /** 409 with `issues` while things to fix remain (thrown as ApiError). */
  import: (id: string) =>
    sendJson<Project>("POST", `/projects/${enc(id)}/import`),
  downloadUrl: (id: string) => `/api/workspace/projects/${enc(id)}/download`,
  /** 422 with `issues: [{path, words}]` on a bad value (thrown as ApiError). */
  createWhatIf: (id: string, body: WhatIfDraft) =>
    sendJson<WhatIf>("POST", `/projects/${enc(id)}/whatifs`, body),
  whatIfConflicts: (id: string, whatifs: string[]) =>
    sendJson<{ conflicts: WhatIfConflict[] }>(
      "POST",
      `/projects/${enc(id)}/whatifs/conflicts`,
      { whatifs },
    ),
  setup: {
    get: (id: string) =>
      sendJson<SetupModel>("GET", `/projects/${enc(id)}/setup`),
    putDraft: (id: string, edit: SetupDraftEdit) =>
      sendJson<SetupModel>("PUT", `/projects/${enc(id)}/setup/draft`, edit),
    deleteDraft: (id: string) =>
      sendJson<SetupModel>("DELETE", `/projects/${enc(id)}/setup/draft`),
    save: (id: string, body: { based_on: string; note?: string }) =>
      sendJson<Project>("POST", `/projects/${enc(id)}/setup/save`, body),
    versions: (id: string) =>
      sendJson<SetupVersion[]>("GET", `/projects/${enc(id)}/setup/versions`),
    diff: (id: string, version: string, against: string) =>
      sendJson<Change[]>(
        "GET",
        `/projects/${enc(id)}/setup/versions/${enc(version)}/diff${query({ against })}`,
      ),
    draftFrom: (id: string, version: string) =>
      sendJson<SetupModel>(
        "POST",
        `/projects/${enc(id)}/setup/draft/from/${enc(version)}`,
      ),
  },
  /** The live builder of one project (T-291): the two calls of `process serve`, per project. */
  liveMeta: (id: string) =>
    sendJson<LiveMeta>("GET", `/projects/${enc(id)}/live/meta`),
  liveRun: (id: string, body: LiveRunRequest) =>
    sendJson<LiveRunResponse>("POST", `/projects/${enc(id)}/live`, body),
};

// The service's job words differ from API-NEEDS B in a few places. The screens see the
// API-NEEDS shape only; these functions are the one place that knows the difference.
const STATUS: Record<string, RunRow["status"]> = {
  completed: "done",
  canceled: "cancelled",
  cancel_requested: "cancelled",
  interrupted: "failed",
};
/** API-NEEDS words → the service's, for the `status` filter. */
const STATUS_FILTER: Record<string, string> = {
  done: "completed",
  cancelled: "canceled",
};
type Progress = { done: number; of: number; eta_seconds: number | null };
type RawJob = Record<string, unknown> & {
  status?: string;
  progress?: unknown;
  reps?: number;
  runs?: number;
};

export const runStatus = (status: string | undefined): RunRow["status"] =>
  STATUS[status ?? ""] ?? (status as RunRow["status"]);

function asProgress(value: unknown): Progress | null {
  if (!value || typeof value !== "object") return null;
  const p = value as Partial<Progress>;
  if (typeof p.done !== "number" || typeof p.of !== "number") return null;
  return { done: p.done, of: p.of, eta_seconds: p.eta_seconds ?? null };
}

/** A list row: `progress` is the share done, 0 to 1. */
export function normalizeRow(raw: RawJob): RunRow {
  const detail = asProgress(raw.progress);
  const progress =
    typeof raw.progress === "number"
      ? raw.progress
      : detail && detail.of
        ? Math.round((detail.done / detail.of) * 1000) / 1000
        : null;
  return {
    ...(raw as unknown as RunRow),
    status: runStatus(raw.status),
    progress,
    runs: raw.runs ?? raw.reps ?? 0,
  };
}

/** One job (`GET /jobs/{id}`, the submit reply): `progress` is `{done, of, eta_seconds}`. */
export function normalizeJob<R = unknown>(raw: RawJob): RunJob<R> {
  const runs = raw.runs ?? raw.reps ?? 0;
  const progress =
    asProgress(raw.progress) ??
    (typeof raw.progress === "number" && runs
      ? { done: Math.round(raw.progress * runs), of: runs, eta_seconds: null }
      : null);
  return {
    ...(raw as unknown as RunJob<R>),
    status: runStatus(raw.status),
    progress,
    runs,
  };
}

export const runsApi = {
  /** One run per what-if entry, same seed. 422 for a forecast with no state; 409 with a
   *  plain sentence when the group is larger than the job limit. */
  submit: async (projectId: string, body: RunRequest): Promise<RunGroup> => {
    const reply = await sendJson<{ group: string; jobs: RawJob[] }>(
      "POST",
      `/projects/${enc(projectId)}/runs`,
      body,
    );
    return {
      group: reply.group,
      jobs: (reply.jobs ?? []).map((j) => normalizeJob(j)),
    };
  },
  /** Newest first. `next` (the X-Next-Cursor header) goes in `before` for the next page. */
  list: async (
    filters: RunFilters = {},
  ): Promise<{ rows: RunRow[]; next: string | null }> => {
    const sent = filters.status
      ? { ...filters, status: STATUS_FILTER[filters.status] ?? filters.status }
      : filters;
    const response = await fetch(
      `/api/workspace/jobs${query({ ...sent, summary: true })}`,
      {
        headers: authHeaders(),
      },
    );
    const rows = await readJson<RawJob[]>(response);
    return {
      rows: rows.map(normalizeRow),
      next: response.headers.get("X-Next-Cursor"),
    };
  },
  facets: (scope: Pick<RunFilters, "client" | "project" | "role"> = {}) =>
    sendJson<RunFacets>("GET", `/jobs/facets${query(scope)}`),
  get: async <R = unknown>(id: string) =>
    normalizeJob<R>(await sendJson<RawJob>("GET", `/jobs/${enc(id)}`)),
  cancel: async (id: string) =>
    normalizeRow(await sendJson<RawJob>("POST", `/jobs/${enc(id)}/cancel`)),
  exportUrl: (id: string) => `/api/workspace/jobs/${enc(id)}/export`,
};

/** N-way compare: 2 to 6 runs against one of them. */
export const compare = async (body: { ids: string[]; baseline?: string }) => {
  const reply = await sendJson<Compare>("POST", "/compare", body);
  return {
    ...reply,
    runs: reply.runs.map((r) => ({ ...r, status: runStatus(r.status) })),
  };
};

export const clientsApi = {
  list: () => sendJson<ClientRow[]>("GET", "/clients"),
  portfolio: (id: string) =>
    sendJson<WorkspacePortfolio>("GET", `/clients/${enc(id)}/portfolio`),
  refresh: async (
    id: string,
    only?: "stale" | "missing" | "all",
    request_key?: string,
  ): Promise<RefreshGroup> => {
    const reply = await sendJson<{
      group: string;
      jobs: RawJob[];
      refused?: RefreshGroup["refused"];
    }>("POST", `/clients/${enc(id)}/refresh`, { only, request_key });
    return {
      refused: reply.refused ?? [],
      group: reply.group,
      jobs: (reply.jobs ?? []).map((j) => normalizeJob(j)),
    };
  },
  exportUrl: (id: string) =>
    `/api/workspace/clients/${enc(id)}/portfolio/export`,
};
