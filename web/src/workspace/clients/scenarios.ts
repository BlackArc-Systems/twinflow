import { authHeaders, filePath, readJson, request, send } from "./transport";
export interface GraphNode {
  id: string;
  kind: string;
  label: string;
  capacity?: number;
  skill?: string;
}
export interface Scenario {
  id: string;
  name: string;
  digest: string;
  parent_id: string | null;
  project_id?: string | null;
  created_at: string;
  capsule: {
    model: Record<string, unknown>;
    snapshot: Record<string, unknown>;
    assumptions: unknown;
    [key: string]: unknown;
  };
  summary: {
    nodes: GraphNode[];
    edges: { source: string; target: string; label: string }[];
    orders: number;
    processes: number;
    stocks: number;
  };
  validity: string;
}
export interface Band {
  mean: number;
  lo: number;
  hi: number;
  p50: number;
  n: number;
}
export interface Experiment {
  id: string;
  scenario_id: string;
  project_id?: string | null;
  domain?: string | null;
  request?: string | null;
  status: string;
  reps: number;
  seed: number;
  created_at: string;
  error: string | null;
  result: {
    domain?: string;
    per_replication?: Record<string, unknown>[];
    metrics: Record<string, number>;
    intervals: {
      completion_by_order: Record<string, Band>;
      completion_distributions?: Record<
        string,
        {
          quantiles: Record<string, number> | null;
          observed_count: number;
          censored_count: number;
          estimability: string;
        }
      >;
      on_time_pct: Band;
    };
    outcomes: {
      replication: number;
      outcome: string;
      termination_reason: string;
    }[];
    interpretation: string;
    [key: string]: unknown;
  } | null;
}
export interface Draft {
  id: string;
  name: string;
  status: string;
  questions: { id: string; question: string }[];
  facts: Record<string, unknown>;
  next_step: string;
}
export interface Example {
  id: string;
  name: string;
  domain?: string;
}

/** What a file is in the project folder layout (D-181). */
export type ProjectFileKind =
  "config" | "state" | "table" | "whatif" | "canvas" | "capsule" | "other";
export interface ProjectRecordFile {
  path: string;
  size: number;
  kind: ProjectFileKind;
}
/** The raw project record of the first T-305 routes (`workspaceApi.project*`). */
export interface ProjectRecord {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
  files: ProjectRecordFile[];
}
/** Run history filters (T-307); every one is optional. */
export interface JobFilters {
  project?: string;
  scenario?: string;
  domain?: string;
  request?: string;
  status?: string;
  since?: string;
  limit?: number;
  cursor?: string;
}
export interface JobPage {
  jobs: Experiment[];
  nextCursor: string | null;
}
export interface CandidateComparison {
  candidate_id: string;
  comparable: boolean;
  mismatches: string[];
  compared: Record<string, unknown> | null;
  delta: Record<string, number>;
}
export interface CompareMany {
  baseline_id: string;
  candidates: CandidateComparison[];
  interpretation: string;
}

export const scenariosApi = {
  health: async (token?: string) =>
    readJson<{ status: string; mcp: "available" | "unavailable" }>(
      await fetch("/api/health", {
        headers:
          token === undefined
            ? authHeaders()
            : token
              ? { Authorization: `Bearer ${token}` }
              : {},
      }),
    ),
  registry: async (kind: "modules" | "adapters") =>
    readJson<Record<string, string[]>>(
      await fetch(`/api/${kind}`, { headers: authHeaders() }),
    ),
  openApi: async () =>
    readJson<Record<string, unknown>>(
      await fetch("/openapi.json", { headers: authHeaders() }),
    ),
  scenarioSchema: () => request<Record<string, unknown>>("/schema"),
  answerDraft: (id: string, answers: { id: string; answer: string }[]) =>
    request<Draft>(`/drafts/${id}/answers`, { answers }),

  scenarios: () => request<Scenario[]>("/scenarios"),
  examples: () => request<Example[]>("/examples"),
  load: (example_id: string) =>
    request<Scenario>("/examples/load", { example_id }),
  import: (name: string, content: string) =>
    request<Scenario>("/scenarios", { name, content }),
  branch: (id: string, name: string, content: string) =>
    request<Scenario>(`/scenarios/${id}/branch`, { name, content }),
  jobs: () => request<Experiment[]>("/jobs"),
  job: (id: string) => request<Experiment>(`/jobs/${encodeURIComponent(id)}`),
  evaluate: (id: string, reps: number) =>
    request<Experiment>(`/scenarios/${id}/evaluate`, {
      reps,
      seed: 42,
      request_key: crypto.randomUUID(),
    }),
  cancel: (id: string) => request<Experiment>(`/jobs/${id}/cancel`, {}),
  drafts: () => request<Draft[]>("/drafts"),
  draft: (name: string, facts: Record<string, string>) =>
    request<Draft>("/drafts", { name, facts }),
  compare: (baseline_id: string, candidate_id: string) =>
    request<{ delta: Record<string, number>; interpretation: string }>(
      "/compare",
      { baseline_id, candidate_id },
    ),
  /** One baseline against several runs; each candidate reports its own mismatches. */
  compareMany: (baseline: string, candidates: string[]) =>
    request<CompareMany>("/compare", { baseline, candidates }),
  /** Filtered run history, newest first, one page at a time. */
  jobHistory: async (filters: JobFilters = {}): Promise<JobPage> => {
    const query = new URLSearchParams();
    for (const [name, value] of Object.entries(filters))
      if (value !== undefined && value !== "") query.set(name, String(value));
    const text = query.toString();
    const response = await fetch(
      `/api/workspace/jobs${text ? `?${text}` : ""}`,
      { headers: authHeaders() },
    );
    const jobs = await readJson<Experiment[]>(response);
    return { jobs, nextCursor: response.headers.get("X-Next-Cursor") };
  },

  projects: () => request<ProjectRecord[]>("/projects"),
  project: (id: string) => request<ProjectRecord>(`/projects/${id}`),
  /** A new project from files; each `path` is relative, like "acme/data/labor.csv". */
  createProject: (files: { path: string; file: Blob }[], name = "") => {
    const form = new FormData();
    form.set("name", name);
    for (const { path, file } of files) {
      form.append("files", file, path.split("/").pop());
      form.append("paths", path);
    }
    return send<ProjectRecord>("/projects", { method: "POST", body: form });
  },
  uploadProjectZip: (zip: Blob, name = "") => {
    const form = new FormData();
    form.set("name", name);
    form.set("archive", zip, "project.zip");
    return send<ProjectRecord>("/projects", { method: "POST", body: form });
  },
  /** Replace or add one file. */
  putProjectFile: (id: string, path: string, content: Blob | string) =>
    send<ProjectRecord>(`/projects/${id}/files/${filePath(path)}`, {
      method: "PUT",
      body: content,
    }),
  deleteProjectFile: (id: string, path: string) =>
    send<ProjectRecord>(`/projects/${id}/files/${filePath(path)}`, {
      method: "DELETE",
    }),
  /** Import the project's .twin.yaml (or the named one) as a scenario. */
  importProject: (id: string, options: { file?: string; name?: string } = {}) =>
    request<Scenario>(`/projects/${id}/import`, options),
};
