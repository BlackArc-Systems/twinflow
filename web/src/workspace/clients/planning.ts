import { request } from "./transport";

export interface SourceBatchReference {
  site_id: string;
  source: string;
  batch_id: string;
  mapping_revision: string;
  event_identities: string[][];
}

interface OperationalSnapshot {
  known_at: string;
  snapshot_id: string;
  site_id?: string;
  status?: "historical";
  ready: boolean;
  freshness: {
    ready: boolean;
    status?: "unconfigured" | "fresh" | "missing" | "stale";
  };
  source_batches?: SourceBatchReference[];
}

interface SourceBatchReceipt {
  batch: Omit<SourceBatchReference, "event_identities"> & {
    expected_cursor: string | null;
    next_cursor: string;
  };
  digest: string;
  inserted: number;
  duplicates: number;
}

export interface ErpValidationReport {
  snapshot_digest: string | null;
  hard_count: number;
  soft_count: number;
  validity: "provisional";
  issues: {
    severity: "hard" | "soft";
    code: string;
    path: string;
    message: string;
    lineage: { table: string; key: string[] } | null;
  }[];
}

export interface PlanningCapabilities {
  schema_version: string;
  mode: string;
  max_solve_seconds: number;
  portfolio_available: boolean;
  production_writeback: boolean;
  solvers: {
    name: string;
    family: string;
    features: string[];
    deterministic: boolean;
  }[];
}

export interface ActionProposal {
  id: string;
  proposal: {
    digest: string;
    action_json: string;
    result_id: string;
    scenario_id?: string;
    expected_operational_revision: string;
  };
  created_at: string;
  mode: string;
}
export const planningApi = {
  erpSchema: () =>
    request<{ schema_version: string; json_schema: Record<string, unknown> }>(
      "/erp/schema",
    ),
  planningCapabilities: () =>
    request<PlanningCapabilities>("/planning/capabilities"),
  validateErpSnapshot: (snapshot: Record<string, unknown>) =>
    request<ErpValidationReport>("/erp/validate", { snapshot }),

  proposals: () => request<ActionProposal[]>("/proposals"),
  propose: (job_id: string, action: Record<string, unknown>) =>
    request<ActionProposal>("/proposals", { job_id, action }),
  approve: (id: string, reviewed_digest: string, reviewer: string) =>
    request<{ approval_id: string; approved_by?: string; expires_at?: string }>(
      `/proposals/${id}/approve`,
      {
        reviewed_digest,
        reviewer,
      },
    ),
  deliver: (
    id: string,
    approval_id: string,
    current_revision: string,
    request_key: string,
  ) =>
    request<{
      mode: string;
      entry: { status: string };
      receipts: { confirmed: boolean }[];
    }>(`/proposals/${id}/dry-run`, {
      approval_id,
      current_revision,
      request_key,
    }),

  contracts: () =>
    request<{
      event_example: unknown[];
      demand_forecast_example?: Record<string, unknown>;
      scheduling_example?: Record<string, unknown>;
      snapshot_example: { known_at: string };
      operational_profiles?: {
        id: string;
        revision: string;
        site_id: string;
      }[];
      forecast_calibration_example?: Record<string, unknown>;
    }>("/tool-contracts"),
  ingest: (records: unknown[]) =>
    request<Record<string, unknown>>("/data/events", { records }),
  operationalSnapshot: (id: string) =>
    request<OperationalSnapshot>(`/data/snapshots/${encodeURIComponent(id)}`),
  sourceBatch: async ({
    site_id,
    source,
    batch_id,
    mapping_revision,
  }: SourceBatchReference) => {
    const receipt = await request<SourceBatchReceipt>(
      `/data/source-batches?${new URLSearchParams({ site_id, source, batch_id })}`,
    );
    if (
      receipt.batch.site_id !== site_id ||
      receipt.batch.source !== source ||
      receipt.batch.batch_id !== batch_id ||
      receipt.batch.mapping_revision !== mapping_revision
    ) {
      throw new Error("The service did not return the requested source batch.");
    }
    return receipt;
  },
  snapshot: (
    known_at: string,
    freshness_rules: {
      name: string;
      source: string;
      maximum_age_seconds: number;
    }[] = [],
    site_id?: string,
    decision_profile_id?: string,
    historical = false,
  ) =>
    request<OperationalSnapshot>("/data/snapshots", {
      known_at,
      freshness_rules,
      site_id,
      decision_profile_id,
      historical,
    }),
  schedule: (scheduleRequest: Record<string, unknown>, backend: string) =>
    request<Record<string, unknown>>("/schedules", {
      request: scheduleRequest,
      backend,
      time_limit: 10,
    }),
  schedulePreflight: (
    scheduleRequest: Record<string, unknown>,
    backend: string,
  ) =>
    request<{
      requirements_met: boolean;
      required_features: string[];
      issues: { code: string; path: string; message: string }[];
    }>("/schedules/preflight", {
      request: scheduleRequest,
      backend,
    }),
};
