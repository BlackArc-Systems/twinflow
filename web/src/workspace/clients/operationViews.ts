import { authHeaders, request, readJson } from "./transport";

export const filters = [
  ["all", "All"],
  ["risks", "Forecast risks"],
  ["projects", "Project issues"],
  ["runs", "Failed runs"],
] as const;
export type Queue = (typeof filters)[number][0];
type ViewRequest = { name: string; project?: string; queue: Queue };
type View = { id: string; name: string; project: string | null; queue: Queue };

export const operationViews = {
  list: (project: string | undefined, before: number | null) => {
    const query = new URLSearchParams();
    if (project) query.set("project", project);
    if (before !== null) query.set("before", String(before));
    return request<{ rows: View[]; before: number | null }>(
      "/operation-views" + (query.size ? "?" + query.toString() : ""),
    );
  },
  save: (body: ViewRequest) => request<View>("/operation-views", body),
  remove: async (id: string) => {
    const response = await fetch(
      "/api/workspace/operation-views/" + encodeURIComponent(id),
      {
        method: "DELETE",
        headers: authHeaders(),
        redirect: "error",
      },
    );
    if (!response.ok) await readJson(response);
    if (response.status !== 204)
      throw new Error("The service did not confirm removal.");
  },
};
