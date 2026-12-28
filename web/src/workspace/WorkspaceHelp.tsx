import { routeHref } from "./routes";
import { WorkspaceLink } from "./WorkspaceLink";

export function WorkspaceHelp({ onImport }: { onImport: () => void }) {
  return (
    <div className="ws-enterprise">
      <header className="ws-page-heading">
        <div>
          <h1>Workspace help</h1>
          <p>Choose an input, run a decision, and find its evidence.</p>
        </div>
      </header>
      <section className="ws-card">
        <h2>Start with what you have</h2>
        <ul>
          <li>
            A process project folder or ZIP belongs in{" "}
            <WorkspaceLink className="ws-link" href={routeHref("projects")}>
              Projects
            </WorkspaceLink>
            . Check the files and import the setup before running it.
          </li>
          <li>
            Choose{" "}
            <button type="button" className="ws-link" onClick={onImport}>
              Import scenario
            </button>{" "}
            for a portable <code>.twin.yaml</code> capsule, or load a starter in{" "}
            <WorkspaceLink className="ws-link" href={routeHref("library")}>
              Scenario library
            </WorkspaceLink>
            .
          </li>
          <li>
            Open{" "}
            <WorkspaceLink className="ws-link" href={routeHref("schedule")}>
              Scheduling
            </WorkspaceLink>{" "}
            for a scheduling problem. Use{" "}
            <WorkspaceLink className="ws-link" href={routeHref("data")}>
              Operational data
            </WorkspaceLink>{" "}
            to import event records and reconcile them at a cutoff.
          </li>
        </ul>
      </section>
      <section className="ws-card">
        <h2>Recover when work stops</h2>
        <dl>
          <dt>Service unavailable or sign-in required</dt>
          <dd>
            Verify the Twinflow service is running. Use{" "}
            <WorkspaceLink className="ws-link" href={routeHref("integrations")}>
              Integrations
            </WorkspaceLink>{" "}
            to authenticate this tab when named caller tokens are enabled.
          </dd>
          <dt>Import blocked or data out of date</dt>
          <dd>
            Check the named file or field. For operational data, review the
            cutoff, missing sources, and freshness requirements before creating
            a new snapshot.
          </dd>
          <dt>Run failed, stopped, or interrupted</dt>
          <dd>
            Open{" "}
            <WorkspaceLink className="ws-link" href={routeHref("history")}>
              Run history
            </WorkspaceLink>{" "}
            and read the run detail. Keep its ID when asking for support. Review
            inputs before submitting a new run.
          </dd>
        </dl>
      </section>
      <section className="ws-card">
        <h2>Read decisions and evidence</h2>
        <p>
          A setup defines the model. A snapshot records the operational inputs
          at a cutoff. P50 and P90 are modeled finish percentiles. Verification
          checks a schedule against the modeled constraints. Action delivery in
          this workspace is a dry run.
        </p>
      </section>
    </div>
  );
}
