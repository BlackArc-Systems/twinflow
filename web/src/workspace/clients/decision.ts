import { authHeaders, readJson } from "./transport";
/** One row of a decision list (DATA-CONTRACT.md 7). */
export interface DecisionRow {
  id: string;
  project: string;
  when: string;
  sentence: string;
  level: string;
}

const DECISION = "/api/v1/decision";

/** The decision views API. `kind` is the view ("race"), `plural` its list ("races"). */
export const decisionApi = {
  list: async (plural: string) =>
    readJson<DecisionRow[]>(
      await fetch(`${DECISION}/${plural}`, { headers: authHeaders() }),
    ),
  view: async <T>(kind: string, id: string, params = "") =>
    readJson<T>(
      await fetch(`${DECISION}/${kind}/${encodeURIComponent(id)}${params}`, {
        headers: authHeaders(),
      }),
    ),
  /** The offline HTML file, as the CLI writes it. */
  exportHtml: async (kind: string, id: string) => {
    const response = await fetch(
      `${DECISION}/${kind}/${encodeURIComponent(id)}/export`,
      { headers: authHeaders() },
    );
    if (!response.ok) await readJson(response);
    return response.text();
  },
};
