import { lazy, type ReactNode } from "react";
import {
  DECISION_VIEWS,
  DecisionList,
  DecisionViewPage,
} from "./DecisionPages";
import { Icon } from "./Icons";
import { OperationsOverview } from "./OperationsOverview";
import { WorkspaceLink } from "./WorkspaceLink";
import type { Scenario } from "./api";
import {
  compareRoute,
  navigate,
  readRoute,
  routeHref,
  type Route,
  type WorkspacePage,
} from "./routes";

const ProjectsPage = lazy(() =>
  import("./projects/ProjectsPage").then((m) => ({ default: m.ProjectsPage })),
);
const NewRunPage = lazy(() =>
  import("./run/NewRunPage").then((m) => ({ default: m.NewRunPage })),
);
const HistoryPage = lazy(() =>
  import("./history/HistoryPage").then((m) => ({ default: m.HistoryPage })),
);
const ComparePage = lazy(() =>
  import("./compare/ComparePage").then((m) => ({ default: m.ComparePage })),
);
const ClientPage = lazy(() =>
  import("./client/ClientPage").then((m) => ({ default: m.ClientPage })),
);
const SetupPage = lazy(() =>
  import("./setup/SetupPage").then((m) => ({ default: m.SetupPage })),
);
const RunResultPage = lazy(() =>
  import("./RunResultPage").then((m) => ({ default: m.RunResultPage })),
);
const ActionReview = lazy(() =>
  import("./ActionReview").then((m) => ({ default: m.ActionReview })),
);
const ScheduleWorkspace = lazy(() =>
  import("./schedule/ScheduleWorkspace").then((m) => ({
    default: m.ScheduleWorkspace,
  })),
);
const DecisionLab = lazy(() =>
  import("./DecisionLab").then((m) => ({ default: m.DecisionLab })),
);
const Integrations = lazy(() =>
  import("./Integrations").then((m) => ({ default: m.Integrations })),
);
const WorkspaceHelp = lazy(() =>
  import("./WorkspaceHelp").then((m) => ({ default: m.WorkspaceHelp })),
);
const BuildView = lazy(() =>
  import("./BuildView").then((m) => ({ default: m.BuildView })),
);
const ScenarioLibrary = lazy(() =>
  import("./ScenarioLibrary").then((m) => ({ default: m.ScenarioLibrary })),
);

const groups = [
  "Operations",
  "Plan",
  "Scenarios",
  "Evidence",
  "Data & administration",
] as const;
type Context = Route & {
  onImport: () => void;
  onBranch: (scenario: Scenario) => void;
  mcp: string;
};
type Feature = {
  id: string;
  label: string;
  group?: (typeof groups)[number];
  icon?: string;
  home?: string;
  twin?: boolean;
  report?: boolean;
  render: (context: Context) => ReactNode;
};

function historyPage({ params }: Context) {
  if (!params.role || /^role:.+$/.test(params.role))
    return (
      <HistoryPage
        key={JSON.stringify([params.client, params.role])}
        filters={params}
      />
    );
  return (
    <section className="ws-page" aria-label="Run history">
      <h1>Run history</h1>
      <p role="alert">
        This role link uses an older format. Open the portfolio and select a
        staff role to see its runs.
      </p>
      {params.client && (
        <WorkspaceLink
          className="ws-link"
          href={routeHref("client", { id: params.client })}
        >
          Return to portfolio
        </WorkspaceLink>
      )}
    </section>
  );
}

const pages = {
  overview: {
    label: "Overview",
    group: "Operations",
    icon: "grid",
    render: ({ params }) => <OperationsOverview params={params} />,
  },
  projects: {
    label: "Projects",
    group: "Operations",
    icon: "folder",
    twin: true,
    render: ({ params }) => <ProjectsPage projectId={params.id ?? null} />,
  },
  schedule: {
    label: "Scheduling",
    group: "Plan",
    icon: "clock",
    render: () => <ScheduleWorkspace />,
  },
  "new-run": {
    label: "New run",
    group: "Scenarios",
    icon: "play",
    twin: true,
    render: ({ params }) => (
      <NewRunPage
        projectId={params.project ?? null}
        request={params.request === "forecast" ? "forecast" : undefined}
        whatif={params.whatif}
        source={params.source}
      />
    ),
  },
  compare: {
    label: "Compare",
    group: "Scenarios",
    icon: "columns",
    twin: true,
    render: ({ params }) => <ComparePage {...compareRoute(params)} />,
  },
  library: {
    label: "Scenario library",
    group: "Scenarios",
    icon: "layers",
    render: (context) => <ScenarioLibrary {...context} />,
  },
  build: {
    label: "Build a twin",
    group: "Scenarios",
    icon: "spark",
    render: () => <BuildView />,
  },
  history: {
    label: "Run history",
    group: "Evidence",
    icon: "clock",
    twin: true,
    render: historyPage,
  },
  actions: {
    label: "Action review",
    group: "Evidence",
    icon: "check",
    render: ({ params }) => (
      <ActionReview key={params.id ?? ""} job={params.id} />
    ),
  },
  data: {
    label: "Operational data",
    group: "Data & administration",
    icon: "box",
    render: ({ params }) => (
      <DecisionLab
        key={JSON.stringify([
          params.snapshot,
          params.demand,
          params.calibration,
        ])}
        snapshotId={params.snapshot}
        demandId={params.demand}
        calibrationId={params.calibration}
      />
    ),
  },
  integrations: {
    label: "Integrations",
    group: "Data & administration",
    icon: "flow",
    render: ({ mcp, params }) => (
      <Integrations mcp={mcp} portfolio={params.portfolio} />
    ),
  },
  "run-result": {
    label: "One run",
    home: "history",
    twin: true,
    render: ({ params }) => <RunResultPage runId={params.id ?? ""} />,
  },
  experiments: {
    label: "Experiment",
    home: "history",
    render: (context) => <ScenarioLibrary {...context} />,
  },
  setup: {
    label: "Setup editor",
    home: "projects",
    twin: true,
    render: ({ params }) => (
      <SetupPage
        projectId={params.project ?? ""}
        view={params.view === "file" ? "file" : "form"}
      />
    ),
  },
  client: {
    label: "Client portfolio",
    home: "projects",
    twin: true,
    render: ({ params }) => <ClientPage clientId={params.id ?? ""} />,
  },
  help: {
    label: "Workspace help",
    render: ({ onImport }) => <WorkspaceHelp onImport={onImport} />,
  },
} satisfies Record<
  WorkspacePage,
  Omit<Feature, "id" | "home"> & { home?: WorkspacePage }
>;

const features: Feature[] = [
  ...Object.entries(pages).map(([id, feature]) => ({ id, ...feature })),
  ...DECISION_VIEWS.flatMap<Feature>((spec) => [
    {
      id: spec.plural,
      label: spec.label,
      group: "Evidence",
      icon: spec.icon,
      report: true,
      render: () => (
        <DecisionList
          spec={spec}
          onOpen={(id) => navigate(spec.kind, { id })}
        />
      ),
    },
    {
      id: spec.kind,
      label: spec.label,
      home: spec.plural,
      render: ({ params }) => (
        <DecisionViewPage
          spec={spec}
          id={params.id ?? ""}
          onBack={() => navigate(spec.plural)}
        />
      ),
    },
  ]),
];

export const findFeature = (page: string) =>
  features.find((feature) => feature.id === page);

export function WorkspaceNavigation({
  active,
  project,
  lastCompareKey,
}: {
  active?: string;
  project?: string;
  lastCompareKey: string;
}) {
  function open(id: string) {
    if (id === "compare") {
      let last = "";
      try {
        last = localStorage.getItem(lastCompareKey) ?? "";
      } catch {
        /* private window */
      }
      const { ids, base } = compareRoute(readRoute(last).params);
      return navigate("compare", { ids, base: base ?? undefined });
    }
    if (id === "projects") return navigate(id, { id: project });
    if (id === "overview" || id === "history" || id === "new-run")
      return navigate(id, { project });
    navigate(id);
  }
  function button(item: Feature) {
    return (
      <button
        key={item.id}
        title={item.label}
        className={active === item.id ? "active" : ""}
        aria-current={active === item.id ? "page" : undefined}
        onClick={() => open(item.id)}
      >
        <Icon name={item.icon ?? "box"} size={19} />
        {item.label}
      </button>
    );
  }
  return (
    <>
      {groups.map((group) => {
        const items = features.filter((item) => item.group === group);
        const reports = items.filter((item) => item.report);
        return (
          <nav aria-label={group} key={group}>
            <div className="ws-nav-label">{group}</div>
            {items.filter((item) => !item.report).map(button)}
            {reports.length > 0 && (
              <details
                className="ws-reports"
                open={reports.some((item) => item.id === active)}
              >
                <summary title="Decision reports">
                  <Icon name="layers" size={19} />
                  Decision reports
                </summary>
                {reports.map(button)}
              </details>
            )}
          </nav>
        );
      })}
    </>
  );
}
