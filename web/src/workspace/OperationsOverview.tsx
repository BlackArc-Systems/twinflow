import { useQuery } from "@tanstack/react-query";
import { projectsApi, runsApi, type RunRow } from "./api";
import { Icon } from "./Icons";
import { routeHref } from "./routes";
import { WorkspaceLink } from "./WorkspaceLink";

const workflows = [
  {
    title: "Plan & schedule",
    icon: "clock",
    description:
      "Check order completion dates and solve finite-capacity schedules.",
    links: [
      {
        label: "Forecast completion dates",
        href: routeHref("new-run", { request: "forecast" }),
      },
      { label: "Open scheduling", href: routeHref("schedule") },
    ],
  },
  {
    title: "Scenarios & simulation",
    icon: "layers",
    description: "Test changes against a baseline and compare run evidence.",
    links: [
      { label: "Open scenario library", href: routeHref("library") },
      { label: "Compare runs", href: routeHref("compare") },
    ],
  },
  {
    title: "Data & integrations",
    icon: "box",
    description:
      "Connect ERPs and agents, validate snapshots, and reconcile operational events.",
    links: [
      { label: "Open integrations", href: routeHref("integrations") },
      { label: "Reconcile events", href: routeHref("data") },
    ],
  },
  {
    title: "Governance",
    icon: "code",
    description: "Review proposed actions and inspect decision evidence.",
    links: [{ label: "Review actions", href: routeHref("actions") }],
  },
];

const statusLabels: Record<RunRow["status"], string> = {
  queued: "Queued",
  running: "Running",
  done: "Completed",
  failed: "Failed",
  cancelled: "Stopped",
};

export function OperationsOverview() {
  const projects = useQuery({
    queryKey: ["projects"],
    queryFn: projectsApi.list,
  });
  const runs = useQuery({
    queryKey: ["operations-recent-runs"],
    queryFn: () => runsApi.list({ limit: 6 }),
    refetchInterval: (query) =>
      query.state.data?.rows.some(
        (row) => row.status === "running" || row.status === "queued",
      )
        ? 2000
        : 30_000,
  });
  return (
    <div className="ws-enterprise">
      <div className="ws-page-heading">
        <div>
          <h1>Operations overview</h1>
          <p>Plan work, test decisions, and review evidence from your twins.</p>
        </div>
        <WorkspaceLink
          className="ws-button primary"
          href={routeHref("new-run")}
        >
          <Icon name="play" size={16} />
          New run
        </WorkspaceLink>
      </div>
      <div className="ws-operation-grid">
        {workflows.map((workflow) => (
          <section className="ws-card ws-operation-card" key={workflow.title}>
            <div className="ws-operation-icon">
              <Icon name={workflow.icon} size={18} />
            </div>
            <h2>{workflow.title}</h2>
            <p>{workflow.description}</p>
            <div className="ws-operation-links">
              {workflow.links.map(({ href, label }) => (
                <WorkspaceLink className="ws-link" href={href} key={href}>
                  {label} <Icon name="arrow" size={14} />
                </WorkspaceLink>
              ))}
            </div>
          </section>
        ))}
      </div>
      <div className="ws-overview-grid">
        <section className="ws-card" aria-labelledby="recent-runs-heading">
          <div className="ws-card-heading">
            <h2 id="recent-runs-heading">Recent runs</h2>
            <WorkspaceLink className="ws-link" href={routeHref("history")}>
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
          {runs.isSuccess && runs.data.rows.length === 0 && (
            <p>Run a project or scenario to see activity here.</p>
          )}
          {runs.data && runs.data.rows.length > 0 && (
            <ul className="ws-activity-list">
              {runs.data.rows.map((row) => (
                <li key={row.id}>
                  <div>
                    <WorkspaceLink
                      className="ws-link"
                      href={routeHref(
                        row.project ? "run-result" : "experiments",
                        { id: row.id },
                      )}
                    >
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
          {projects.data && projects.data.length > 0 && (
            <ul className="ws-activity-list">
              {projects.data.slice(0, 6).map((project) => (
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
