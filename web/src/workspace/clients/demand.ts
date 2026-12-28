import { request } from "./transport";

export type DemandRecord = {
  id: string;
  input_sha256: string;
  schema_version: "twinflow.demand-forecast/1";
  revision: string;
  method: string;
  history_through: string;
  days: string[];
  series: {
    site_id: string;
    item_id: string;
    unit: string;
    model_forecast: number[];
    forecast: number[];
    overrides: {
      day: string;
      owner: string;
      reason: string;
      quantity: number;
    }[];
    holdout: { days: number; candidate_mae: number; naive_mae: number } | null;
  }[];
  totals: {
    level: "site" | "item" | "network";
    group: string | null;
    unit: string;
    forecast: number[];
  }[];
};

const path = "/data/demand-forecasts";
const validId = /^df-[a-f0-9]{64}$/;
function checked(data: DemandRecord, id?: string) {
  if (
    !validId.test(data.id) ||
    data.schema_version !== "twinflow.demand-forecast/1" ||
    data.id !== "df-" + data.input_sha256 ||
    (id && data.id !== id) ||
    !data.days?.length ||
    !data.series?.length ||
    !data.totals?.length ||
    data.series.some(
      (row) =>
        row.forecast.length !== data.days.length ||
        row.model_forecast.length !== data.days.length,
    ) ||
    data.totals.some((row) => row.forecast.length !== data.days.length)
  )
    throw new Error(
      "Demand evidence is incomplete or does not match the requested forecast.",
    );
  return data;
}
export async function loadDemand(id: string) {
  if (!validId.test(id)) throw new Error("Choose a saved forecast ID.");
  return checked(await request<DemandRecord>(path + "/" + id), id);
}
export async function createDemand(recipe: Record<string, unknown>) {
  const result = checked(await request<DemandRecord>(path, recipe));
  if (result.revision !== String(recipe.revision).trim())
    throw new Error(
      "The saved revision does not match the submitted forecast.",
    );
  return result;
}
