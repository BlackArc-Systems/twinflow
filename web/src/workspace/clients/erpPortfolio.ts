import { request } from "./transport";

type Candidate = {
  candidate_id: string;
  plan_id: string;
  verified: boolean;
  digest: string;
};
type Evidence = {
  portfolio_id: string;
  problem_id: string;
  problem_digest: string;
  snapshot_digest: string;
  snapshot_schema: string;
  source: {
    system: string;
    instance: string;
    extractor: string;
    extractor_version: string;
    generation: string | null;
  };
  as_of: string;
  plant_timezone: string;
  profile_digest: string;
  profile_sequence: number | null;
  profile_signed: boolean;
  k_table_digest: string | null;
  k_table_sequence: number | null;
  builder_version: string;
  twinflow_version: string;
  ortools_version: string | null;
  calendars_digest: string;
  objective: Record<string, unknown>;
  overrides: Record<string, unknown>[];
  seed: number;
  budget_seconds: number;
  pipelines: string[] | null;
  candidates: Candidate[];
  outcome_digest: string;
  replay_of: string | null;
  validity: string;
  evidence_kind: "erp_portfolio_lineage/1";
};
type Portfolio = {
  portfolio_id: string;
  problem_id: string;
  plan_ids: string[];
  recommended_plan_id: string | null;
};
type Build = {
  problem_id: string | null;
  snapshot_digest: string | null;
  status: "ready" | "blocked";
  issues: { message: string }[];
};

async function evidence(id: string): Promise<Evidence> {
  if (!id || id === "." || id === ".." || /[/\\]/.test(id))
    throw new Error("Enter a portfolio ID without a path.");
  const data = await request<Evidence>(
    `/portfolios/${encodeURIComponent(id)}/evidence`,
  );
  if (
    data.portfolio_id !== id ||
    data.evidence_kind !== "erp_portfolio_lineage/1" ||
    !Array.isArray(data.candidates) ||
    !data.outcome_digest ||
    !data.source
  )
    throw new Error(
      "The response does not identify the requested portfolio evidence.",
    );
  return data;
}

async function replay(original: Evidence, requestKey: string) {
  const id = original.portfolio_id;
  const record = await request<Portfolio>(
    `/portfolios/${encodeURIComponent(id)}/replay`,
    { portfolio_id: id, request_key: requestKey },
  );
  if (
    !record.portfolio_id ||
    record.portfolio_id === id ||
    record.problem_id !== original.problem_id
  )
    throw new Error(
      "The replay did not identify a new portfolio for this problem.",
    );
  const copy = await evidence(record.portfolio_id);
  if (
    copy.replay_of !== id ||
    copy.problem_id !== original.problem_id ||
    copy.problem_digest !== original.problem_digest ||
    copy.snapshot_digest !== original.snapshot_digest ||
    copy.outcome_digest !== original.outcome_digest ||
    copy.candidates.length !== original.candidates.length ||
    copy.candidates.some(
      (candidate, i) =>
        candidate.digest !== original.candidates[i].digest ||
        candidate.verified !== original.candidates[i].verified ||
        candidate.candidate_id !== original.candidates[i].candidate_id ||
        candidate.plan_id !== record.plan_ids[i],
    )
  )
    throw new Error(
      "Replay could not be confirmed against the original candidate evidence.",
    );
  return copy;
}

async function baseline(file: File, digest: string, requestKey: string) {
  const snapshot = JSON.parse(await file.text());
  const build = await request<Build>("/erp/problems", { snapshot });
  if (build.status !== "ready" || !build.problem_id)
    throw new Error(
      build.issues?.[0]?.message ||
        "This snapshot cannot be built with the active profile.",
    );
  if (build.snapshot_digest !== digest)
    throw new Error(
      "The build used a different snapshot. Validate the source again.",
    );
  const portfolio = await request<Portfolio>("/plans/portfolio", {
    problem_id: build.problem_id,
    portfolio: ["baseline"],
    seed: 17,
    time_budget_seconds: 2,
    request_key: requestKey,
  });
  if (portfolio.problem_id !== build.problem_id || !portfolio.portfolio_id)
    throw new Error("The saved portfolio does not identify this problem.");
  return portfolio;
}

export const erpPortfolio = { evidence, replay, baseline };
