import { useQuery } from "@tanstack/react-query";
import { projectsApi, runsApi } from "./api";
import { keys } from "./scope";
import { WorkspaceLink } from "./WorkspaceLink";
import { routeHref, type Route } from "./routes";

/** Read the same project/run cached by the active screen. A project's newest
 * input date is distinct from the state used in historical evidence. */
export function ProjectContext({
  project,
  route,
}: {
  project: string;
  route: Route;
}) {
  const { page, params } = route;
  const evidence =
    page === "run-result"
      ? params.id
      : page === "new-run"
        ? params.source
        : page === "compare"
          ? params.base
          : undefined;
  const detail = useQuery({
    queryKey: keys.project(project),
    queryFn: () => projectsApi.get(project),
    enabled: false,
  });
  const rows = useQuery({
    queryKey: keys.projects,
    queryFn: projectsApi.list,
    enabled: page === "history" || page === "setup",
    staleTime: 30000,
    retry: false,
  });
  const job = useQuery({
    queryKey: keys.run(evidence),
    queryFn: () => runsApi.get(evidence!),
    enabled: false,
  });
  const current = rows.data?.find((row) => row.id === project) ?? detail.data;
  const verified =
    job.data?.id === evidence && job.data?.project === project
      ? job.data
      : undefined;
  const label = verified?.project_label || current?.label || project;
  const date = evidence ? verified?.state_as_of : current?.state_as_of;
  const setup = evidence
    ? verified?.config_version
    : detail.data?.imported?.config_version;
  return (
    <div
      role="group"
      aria-label="Project context"
      className="ws-project-context"
    >
      <WorkspaceLink
        className="ws-link"
        href={routeHref("overview", { project })}
      >
        Operations · {label}
      </WorkspaceLink>
      {evidence && (
        <span>
          {page === "compare" ? "Baseline" : "Evidence"} · {evidence}
        </span>
      )}
      {setup && <span>Setup · {setup}</span>}
      {date && (
        <span>
          {evidence ? "Run" : "Project"} state as of {date}
        </span>
      )}
      <span>
        {date && current?.state_as_of && current.state_as_of !== date
          ? "Project date differs"
          : "Feed freshness unverified"}
      </span>
    </div>
  );
}
