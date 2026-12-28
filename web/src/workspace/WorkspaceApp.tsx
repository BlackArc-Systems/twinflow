import {
  Component,
  Suspense,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, workspaceApi, type Scenario } from "./api";
import { ImportDialog } from "./ImportDialog";
import { WorkspaceNavigation, findFeature } from "./features";
import { useProjectScope } from "./scope";
import { ProjectContext } from "./ProjectContext";
import { Icon } from "./Icons";
import { WorkspaceLink, followWorkspaceLink } from "./WorkspaceLink";
import {
  ROUTE_EVENT,
  navigate,
  currentRoute,
  routeHref,
  compareRoute,
} from "./routes";
import "../decision/fonts/fonts.css";
import "../decision/decision.css";
import "./workspace.css";
import "./navigation.css";

const LAST_COMPARE = "tf-last-compare";

class PageBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <section role="alert" className="ws-error">
        This page could not be displayed.
        <button onClick={() => this.setState({ failed: false })}>
          Try again
        </button>
        <WorkspaceLink className="ws-link" href="?page=overview">
          Return to Operations
        </WorkspaceLink>
      </section>
    );
  }
}

export default function WorkspaceApp() {
  const cache = useQueryClient();
  const [route, setRoute] = useState(() => currentRoute());
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const sync = () => {
      setRoute(currentRoute());
      if (
        document
          .getElementById("workspace-navigation")
          ?.contains(document.activeElement)
      ) {
        menuButton.current?.focus();
      }
      setMenuOpen(false);
    };
    window.addEventListener(ROUTE_EVENT, sync);
    window.addEventListener("popstate", sync);
    return () => {
      window.removeEventListener(ROUTE_EVENT, sync);
      window.removeEventListener("popstate", sync);
    };
  }, []);
  const { page, params } = route;
  const health = useQuery({
    queryKey: ["service-health"],
    queryFn: () => workspaceApi.health(),
    refetchInterval: 30_000,
  });

  useEffect(() => {
    if (page !== "compare" || !params.ids) return;
    try {
      const { ids, base } = compareRoute(params);
      localStorage.setItem(
        LAST_COMPARE,
        routeHref("compare", { ids, base: base ?? undefined }),
      );
    } catch {
      // a private window: Compare opens empty next time
    }
  }, [page, params]);

  const [dialog, setDialog] = useState<"import" | Scenario | null>(null);
  const feature = findFeature(page);
  const scope = useProjectScope(route);
  const onImport = () => setDialog("import");
  const mcp = health.isPending
    ? "Checking availability…"
    : health.isError
      ? "Availability could not be checked"
      : health.data?.mcp === "available"
        ? "available"
        : "Unavailable on this server";
  return (
    <div
      onClick={followWorkspaceLink}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !menuOpen || dialog) return;
        setMenuOpen(false);
        menuButton.current?.focus();
      }}
      className={feature?.twin ? "ws-shell ws-twin" : "ws-shell"}
    >
      <button
        type="button"
        className="ws-mobile-menu"
        ref={menuButton}
        aria-controls="workspace-navigation"
        aria-expanded={menuOpen}
        onClick={() => setMenuOpen(!menuOpen)}
      >
        <Icon name="layers" size={20} />
        {menuOpen ? "Close navigation" : "Workspace menu"}
      </button>
      <aside
        id="workspace-navigation"
        className="ws-sidebar"
        data-mobile-open={menuOpen}
      >
        <WorkspaceLink
          className="ws-brand"
          href={routeHref("overview", { project: scope })}
          aria-label="TwinFlow overview"
        >
          <span className="ws-logo">
            <Icon name="layers" size={24} />
          </span>
          twinflow<span className="ws-brand-dot">.</span>
        </WorkspaceLink>
        <WorkspaceNavigation
          active={feature?.home ?? feature?.id}
          project={scope}
          lastCompareKey={LAST_COMPARE}
        />
      </aside>
      <div className="ws-content">
        <header className="ws-topbar">
          <div>
            <span className="ws-service-status">
              <span
                className={`ws-status-dot ${health.isError ? "failed" : health.data?.status === "ok" ? "completed" : ""}`}
              />
              {health.isPending ? (
                "Checking service"
              ) : health.error instanceof ApiError &&
                health.error.status === 401 ? (
                <WorkspaceLink className="ws-link" href="?page=integrations">
                  Sign in
                </WorkspaceLink>
              ) : !health.isError && health.data?.status === "ok" ? (
                "Service online"
              ) : (
                "Service unavailable"
              )}
            </span>
            <span className="ws-topbar-divider">/</span>
            <span className="ws-topbar-crumb">
              {feature?.label ?? "Page unavailable"}
            </span>
          </div>
          <div className="ws-topbar-actions">
            <WorkspaceLink
              className="ws-help-link"
              href={routeHref("help")}
              aria-label="Workspace help"
            >
              Help
            </WorkspaceLink>
            <a href="/docs" target="_blank" rel="noreferrer">
              API reference
              <Icon name="code" size={15} />
            </a>
            <button
              className="ws-button small"
              onClick={() => setDialog("import")}
            >
              <Icon name="upload" size={15} />
              Import scenario
            </button>
          </div>
        </header>
        {scope && feature?.twin && (
          <ProjectContext project={scope} route={route} />
        )}
        <main className="ws-main">
          <PageBoundary key={page}>
            <Suspense fallback={<p role="status">Loading workspace page…</p>}>
              {feature ? (
                feature.render({ ...route, onImport, onBranch: setDialog, mcp })
              ) : (
                <section className="ws-card">
                  <h1>Page unavailable</h1>
                  <WorkspaceLink className="ws-link" href="?page=overview">
                    Return to Operations
                  </WorkspaceLink>
                </section>
              )}
            </Suspense>
          </PageBoundary>
        </main>
        <footer className="ws-footer">
          <span>twinflow · operational decision workspace</span>
          <span>Model → experiment → evidence</span>
        </footer>
      </div>
      {dialog && (
        <ImportDialog
          parent={dialog === "import" ? undefined : dialog}
          onClose={() => setDialog(null)}
          onImported={(scenario) => {
            void cache.invalidateQueries({ queryKey: ["scenarios"] });
            setDialog(null);
            navigate("library", { scenario: scenario.id });
          }}
        />
      )}
    </div>
  );
}
