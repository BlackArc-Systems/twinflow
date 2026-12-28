import { SavedViews } from "./SavedViews";
import { filters } from "./clients/operationViews";
import { ForecastRisks } from "./ForecastRisks";
import { keys } from "./scope";
import { useQuery } from "@tanstack/react-query";
import { projectsApi, runsApi, type RunRow } from "./api";
import { Icon } from "./Icons";
import { navigate, type Route, routeHref } from "./routes";
import "./operations.css";
import { WorkspaceLink } from "./WorkspaceLink";

const workflows = (project?: string) => [
  {
    label: "Forecast completion dates",
    href: routeHref("new-run", { project, request: "forecast" }),
  },
  { label: "Open scheduling", href: routeHref("schedule") },
  { label: "Open scenario library", href: routeHref("library") },
  { label: "Compare runs", href: routeHref("compare") },
  { label: "Open integrations", href: routeHref("integrations") },
  { label: "Reconcile events", href: routeHref("data") },
  { label: "Review actions", href: routeHref("actions") },
];

const statusLabels: Record<RunRow["status"], string> = {
  queued: "Queued",
  running: "Running",
  done: "Completed",
  failed: "Failed",
  cancelled: "Stopped",
};

function runHref(row: RunRow) {
  return routeHref(row.project ? "run-result" : "experiments", { id: row.id });
}

export function OperationsOverview({ params }: Pick<Route, "params">) {
  const project = params.project || undefined;
  const projects = useQuery({
    queryKey: keys.projects,
    queryFn: projectsApi.list,
    refetchInterval: 30_000,
  });
  const runs = useQuery({
    queryKey: keys.queue("recent", project),
    queryFn: () => runsApi.list({ project, limit: 6 }),
    refetchInterval: (query) =>
      query.state.data?.rows.some(
        (row) => row.status === "running" || row.status === "queued",
      )
        ? 2000
        : 30_000,
  });
  const failures = useQuery({
    queryKey: keys.queue("failed", project),
    queryFn: () => runsApi.list({ project, status: "failed", limit: 6 }),
    refetchInterval: 30_000,
  });
  const scope = params.queue;
  const filter = filters.find(([key]) => key === scope)?.[0] ?? "all";
  const showProjects = filter === "all" || filter === "projects";
  const showFailures = filter === "all" || filter === "runs";
  const showRisks = filter === "all" || filter === "risks";
  const scoped = (projects.data ?? []).filter(
    (p) => !project || p.id === project,
  );
  const unknown = !!project && projects.isSuccess && !scoped.length;
  const recent =
    runs.data?.rows.filter((row) => !project || row.project === project) ?? [];
  const blockers = showProjects
    ? scoped
        .filter((project) => project.problems > 0)
        .sort(
          (a, b) => b.problems - a.problems || a.label.localeCompare(b.label),
        )
    : [];
  const failed = showFailures
    ? (failures.data?.rows ?? []).filter(
        (run) =>
          run.status === "failed" && (!project || run.project === project),
      )
    : [];
  const loading =
    (showProjects && projects.isPending) ||
    (showFailures && failures.isPending);
  const complete =
    (!showProjects || projects.isSuccess) &&
    (!showFailures || failures.isSuccess);
  return (
    <div className="ws-enterprise">
      <div className="ws-card ws-scope">
        <label>
          Project scope
          <select
            value={project ?? ""}
            onChange={(e) =>
              navigate("overview", {
                project: e.target.value,
                queue: params.queue,
              })
            }
          >
            <option value="">All projects</option>
            {project && !scoped.length && (
              <option value={project}>{project}</option>
            )}
            {projects.data?.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        </label>
        {project && scoped.length > 0 && (
          <span>
            {scoped[0].state_as_of
              ? "Project state as of " + scoped[0].state_as_of
              : "No state date available"}
          </span>
        )}
        <SavedViews
          project={project}
          queue={filter}
          projects={projects.data ?? []}
        />
      </div>
      {unknown && (
        <p role="alert">
          This project is unavailable. Choose another project to continue.
        </p>
      )}
      <div className="ws-page-heading">
        <div>
          <h1>Operations overview</h1>
          <p>Plan work, test decisions, and review evidence from your twins.</p>
        </div>
        <WorkspaceLink
          className="ws-button primary"
          href={routeHref("new-run", { project })}
        >
          <Icon name="play" size={16} />
          New run
        </WorkspaceLink>
      </div>
      <section className="ws-card ws-queue" aria-labelledby="queue-heading">
        <div className="ws-queue-heading">
          <h2 id="queue-heading">Needs attention</h2>
          <div role="group" aria-label="Filter exceptions">
            {filters.map(([key, label]) => (
              <button
                key={key}
                className="ws-button small"
                aria-pressed={key === filter}
                onClick={() =>
                  navigate("overview", {
                    project,
                    queue: key === "all" ? undefined : key,
                  })
                }
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {showRisks &&
          !unknown &&
          (project ? (
            <ForecastRisks key={project} project={project} params={params} />
          ) : (
            <p>
              Choose a project to inspect order risks from its latest completed
              baseline.
            </p>
          ))}
        {loading && <p role="status">Checking for issues…</p>}
        {showProjects && projects.isError && (
          <p>
            {projects.data
              ? "Project checks may be out of date."
              : "Project checks are unavailable."}{" "}
            <button
              className="ws-linkbtn"
              onClick={() => void projects.refetch()}
            >
              Retry project checks
            </button>
          </p>
        )}
        {showFailures && failures.isError && (
          <p role="alert">
            {failures.data
              ? "Showing last loaded failures. Refresh failed."
              : "Failed runs are unavailable."}{" "}
            <button
              className="ws-linkbtn"
              onClick={() => void failures.refetch()}
            >
              Retry failed runs
            </button>
          </p>
        )}
        {!unknown &&
          filter !== "risks" &&
          complete &&
          !blockers.length &&
          !failed.length && (
            <p>
              {filter === "all"
                ? "No project issues or failed runs found."
                : filter === "projects"
                  ? "No project issues found."
                  : "No failed runs found."}
            </p>
          )}
        {!!(blockers.length || failed.length) && (
          <ul className="ws-activity-list">
            {blockers.slice(0, 6).map((project) => (
              <li key={"project-" + project.id}>
                <span className="ws-queue-kind">
                  {project.problems}{" "}
                  {project.problems === 1 ? "issue" : "issues"}
                </span>
                <div>
                  <strong>{project.label}</strong>
                  <small>
                    {project.client?.label ? project.client.label + " · " : ""}
                    Check the flagged inputs before importing.
                  </small>
                </div>
                <WorkspaceLink
                  className="ws-link"
                  href={routeHref("projects", { id: project.id })}
                >
                  Review inputs <Icon name="arrow" size={14} />
                </WorkspaceLink>
              </li>
            ))}
            {failed.map((run) => (
              <li key={"run-" + run.id}>
                <span className="ws-queue-kind">Failed run</span>
                <div>
                  <strong>
                    {run.project_label || run.project || "Scenario experiment"}
                  </strong>
                  <small>
                    {run.problem?.words ||
                      run.sentence ||
                      "Open the run for details."}
                  </small>
                  <small>
                    <time dateTime={run.created_at}>
                      {new Date(run.created_at).toLocaleString()}
                    </time>{" "}
                    · {run.id}
                  </small>
                </div>
                <WorkspaceLink className="ws-link" href={runHref(run)}>
                  Inspect run <Icon name="arrow" size={14} />
                </WorkspaceLink>
              </li>
            ))}
          </ul>
        )}
        <div className="ws-queue-links">
          {blockers.length > 6 && (
            <WorkspaceLink className="ws-link" href={routeHref("projects")}>
              Showing 6 of {blockers.length} affected projects · View all
              projects
            </WorkspaceLink>
          )}
          {showFailures && failures.data && failed.length > 0 && (
            <WorkspaceLink
              className="ws-link"
              href={routeHref("history", { project, status: "failed" })}
            >
              {failures.data.next ? "Showing 6 latest failures · " : ""}View all
              failed runs
            </WorkspaceLink>
          )}
        </div>
      </section>
      <div
        role="group"
        aria-label="Planning shortcuts"
        className="ws-operation-links"
      >
        {workflows(project).map(({ href, label }) => (
          <WorkspaceLink className="ws-link" href={href} key={href}>
            {label} <Icon name="arrow" size={14} />
          </WorkspaceLink>
        ))}
      </div>
      <div className="ws-overview-grid">
        <section className="ws-card" aria-labelledby="recent-runs-heading">
          <div className="ws-card-heading">
            <h2 id="recent-runs-heading">Recent runs</h2>
            <WorkspaceLink
              className="ws-link"
              href={routeHref("history", { project })}
            >
              Run history
            </WorkspaceLink>
          </div>
          {runs.isPending && <p role="status">Loading run history…</p>}
          {runs.isError && (
            <p role="alert">
              {runs.data
                ? "Showing the last loaded runs. Refresh failed."
                : "Run history is unavailable."}{" "}
              <button
                className="ws-linkbtn"
                onClick={() => void runs.refetch()}
              >
                Retry
              </button>
            </p>
          )}
          {runs.isSuccess && recent.length === 0 && (
            <p>Run a project or scenario to see activity here.</p>
          )}
          {runs.data && recent.length > 0 && (
            <ul className="ws-activity-list">
              {recent.map((row) => (
                <li key={row.id}>
                  <div>
                    <WorkspaceLink className="ws-link" href={runHref(row)}>
                      {row.project_label ||
                        row.project ||
                        "Scenario experiment"}
                    </WorkspaceLink>
                    <small>{row.sentence}</small>
                  </div>
                  <span className="ws-badge">{statusLabels[row.status]}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section
          className="ws-card"
          aria-labelledby="workspace-projects-heading"
        >
          <div className="ws-card-heading">
            <h2 id="workspace-projects-heading">Projects</h2>
            <WorkspaceLink className="ws-link" href={routeHref("projects")}>
              View all
            </WorkspaceLink>
          </div>
          {projects.isPending && <p role="status">Loading projects…</p>}
          {projects.isError && (
            <p role="alert">
              {projects.data
                ? "Showing the last loaded projects. Refresh failed."
                : "Projects are unavailable."}{" "}
              <button
                className="ws-linkbtn"
                onClick={() => void projects.refetch()}
              >
                Retry
              </button>
            </p>
          )}
          {projects.isSuccess && projects.data.length === 0 && (
            <p>
              <WorkspaceLink className="ws-link" href={routeHref("projects")}>
                Import a project
              </WorkspaceLink>{" "}
              to start planning.
            </p>
          )}
          {projects.data && scoped.length > 0 && (
            <ul className="ws-activity-list">
              {scoped.slice(0, 6).map((project) => (
                <li key={project.id}>
                  <WorkspaceLink
                    className="ws-link"
                    href={routeHref("projects", { id: project.id })}
                  >
                    {project.label}
                  </WorkspaceLink>
                  {project.problems > 0 && (
                    <span className="ws-badge">
                      {project.problems}{" "}
                      {project.problems === 1 ? "issue" : "issues"}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
