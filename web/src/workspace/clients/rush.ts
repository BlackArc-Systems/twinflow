import { request } from "./transport";
import type { erpPortfolio } from "./erpPortfolio";

export type RushSource = Awaited<ReturnType<typeof erpPortfolio.evidence>>;
export type RushOrder = {
  order_id: string;
  item_id: string;
  quantity: number;
  due: string;
  customer_id?: string;
  routing_id?: string;
  bom_id?: string;
  material_site_id?: string;
};

export type MaterialEvidence = {
  status: "covered" | "short" | "unavailable";
  snapshot_digest: string;
  as_of: string;
  site_id: string | null;
  bom_id: string | null;
  bom_revision: string | null;
  bom_lineage: { table: string; key: string[] } | null;
  components: {
    item_id: string;
    uom: string | null;
    required_qty: number | null;
    reported_available_qty: number | null;
    open_requirement_qty: number | null;
    remaining_qty: number | null;
    shortage_qty: number | null;
    inventory_lineage: { table: string; key: string[] } | null;
  }[];
  issues: { code: string; item_id: string | null; message: string }[];
};

type Estimate = {
  order_id: string;
  item_id: string;
  quantity: number;
  requested_due_at: string;
  planned_shop_finish_at: string | null;
  planned_route_finish_at: string | null;
  meets_requested_date: boolean | null;
};

export type RushRecord = {
  plan_id: string;
  previous_plan_id: string | null;
  problem_id: string;
  status: "OPTIMAL" | "FEASIBLE" | "INFEASIBLE" | "UNKNOWN";
  verified: boolean;
  validity: "provisional";
  evidence_kind: "rush_insert";
  date_estimate?: Estimate | null;
  material_evidence?: MaterialEvidence | null;
  displaced_commitments?: {
    job_id: string;
    shop_due_at: string;
    before_shop_finish_at: string;
    after_shop_finish_at: string;
    added_lateness_seconds: number;
  }[];
  relaxations: {
    job_id: string;
    old_due: number;
    new_due: number;
    reason: string;
  }[];
  issues?: { code: string; path: string; message: string }[];
};

export function verifiedPlans(source: RushSource) {
  return source.candidates.filter(
    (c) =>
      c.verified === true &&
      c.candidate_id &&
      c.digest &&
      c.plan_id &&
      ![".", ".."].includes(c.plan_id),
  );
}

export async function assessRush(
  source: RushSource,
  plan: string,
  rush: RushOrder,
  key: string,
) {
  if (!verifiedPlans(source).some((c) => c.plan_id === plan)) {
    throw new Error("Choose a verified plan in this portfolio.");
  }
  const result = await request<RushRecord>(
    `/plans/${encodeURIComponent(plan)}/rush`,
    {
      plan_id: plan,
      rush,
      request_key: key,
      seed: 17,
      time_budget_seconds: 5,
    },
  );
  const estimate = result.date_estimate;
  const material = result.material_evidence;
  if (
    material &&
    (!material.snapshot_digest ||
      material.snapshot_digest !== source.snapshot_digest ||
      Date.parse(material.as_of) !== Date.parse(source.as_of) ||
      material.site_id !== (rush.material_site_id ?? null) ||
      material.bom_id !== (rush.bom_id ?? null) ||
      !Array.isArray(material.components) ||
      !Array.isArray(material.issues) ||
      (material.status !== "unavailable" &&
        (!material.site_id || !material.bom_id || !material.components.length)))
  )
    throw new Error(
      "Material evidence does not match the requested site, bill of materials and snapshot.",
    );
  if (
    !result.plan_id ||
    result.plan_id === plan ||
    result.problem_id !== source.problem_id ||
    result.evidence_kind !== "rush_insert" ||
    result.validity !== "provisional" ||
    !Array.isArray(result.relaxations) ||
    result.previous_plan_id !== plan ||
    (estimate &&
      (estimate.order_id !== rush.order_id ||
        estimate.item_id !== rush.item_id ||
        estimate.quantity !== rush.quantity ||
        Date.parse(estimate.requested_due_at) !== Date.parse(rush.due)))
  ) {
    throw new Error(
      "The rush evidence does not match the selected plan and order. Check the saved portfolio.",
    );
  }
  return result;
}

/** A verified solve can still miss the date or lack fulfillment evidence. */
export function rushOutcome(record: RushRecord) {
  if (
    record.verified !== true ||
    !["FEASIBLE", "OPTIMAL"].includes(record.status)
  ) {
    return "Unverified schedule. No date assessment available.";
  }
  const estimate = record.date_estimate;
  if (
    !estimate?.planned_route_finish_at ||
    typeof estimate.meets_requested_date !== "boolean" ||
    !Number.isFinite(Date.parse(estimate.planned_route_finish_at))
  ) {
    return "Verified schedule. Route finish unavailable.";
  }
  if (!estimate.meets_requested_date) return "Route misses the requested date.";
  if (record.displaced_commitments?.length || record.relaxations.length)
    return "Route meets the date. Review affected orders.";
  return "Route meets the requested date in this plan.";
}
