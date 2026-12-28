import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { runsApi } from "./api";
import type { Route } from "./routes";

export const keys = {
  projects: ["projects"] as const,
  project: (id?: string | null) => ["project", id] as const,
  run: (id?: string) => ["run", id] as const,
  queue: (kind: string, project?: string) =>
    ["operations", kind, project] as const,
  history: (filters: object) => ["runs", filters] as const,
  facets: (scope: object) => ["run-facets", scope] as const,
};

// Follow an explicit URL, including a return to all projects. On global pages
// remember only where to return, without claiming that those pages are filtered.
export function useProjectScope({ page, params }: Route) {
  const [last, setLast] = useState<string>();
  const evidence =
    page === "run-result"
      ? params.id
      : page === "compare"
        ? params.base
        : undefined;
  const run = useQuery({
    queryKey: keys.run(evidence),
    queryFn: () => runsApi.get(evidence!),
    enabled: false,
  });
  const project =
    page === "projects"
      ? params.id
      : ["history", "new-run", "overview", "setup"].includes(page)
        ? params.project
        : page === "run-result" || (page === "compare" && evidence)
          ? run.data?.id === evidence
            ? (run.data?.project ?? undefined)
            : undefined
          : page === "client"
            ? undefined
            : last;
  useEffect(() => setLast(project), [project]);
  return project;
}
