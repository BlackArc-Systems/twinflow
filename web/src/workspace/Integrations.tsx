import { ErpBaseline, ErpPortfolio } from "./ErpPortfolio";
import { serviceSession } from "./clients/transport";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ContractDownloads } from "./ContractDownloads";
import { download, setServiceToken, workspaceApi } from "./api";
import { Icon } from "./Icons";
import { routeHref } from "./routes";
import { WorkspaceLink } from "./WorkspaceLink";

const MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024;
const ISSUE_PAGE = 20;
export function Integrations({
  mcp,
  portfolio,
}: {
  mcp: string;
  portfolio?: string;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [issuePage, setIssuePage] = useState(0);
  const capabilities = useQuery({
    queryKey: ["planning-capabilities"],
    queryFn: workspaceApi.planningCapabilities,
  });
  const validate = useMutation({
    mutationFn: async (snapshot: File) => {
      if (snapshot.size > MAX_SNAPSHOT_BYTES) {
        throw new Error("Choose an ERP snapshot smaller than 16 MiB.");
      }
      const payload: unknown = JSON.parse(await snapshot.text());
      if (
        payload === null ||
        typeof payload !== "object" ||
        Array.isArray(payload)
      ) {
        throw new Error(
          "Choose a JSON object in the TwinFlow ERP snapshot format.",
        );
      }
      return workspaceApi.validateErpSnapshot(
        payload as Record<string, unknown>,
      );
    },
  });
  const report = validate.data;
  const firstIssue = issuePage * ISSUE_PAGE;
  return (
    <div className="ws-enterprise">
      <div className="ws-page-heading">
        <div>
          <h1>Integrations</h1>
          <p>
            Connect ERPs and agents, validate snapshots, and inspect the modules
            available on this server.
          </p>
        </div>
        <WorkspaceLink className="ws-button" href={routeHref("data")}>
          Operational data <Icon name="arrow" size={16} />
        </WorkspaceLink>
      </div>
      {portfolio && (
        <ErpPortfolio
          key={JSON.stringify([serviceSession(), portfolio])}
          portfolio={portfolio}
        />
      )}
      <Connection mcp={mcp} />
      <div className="ws-overview-grid">
        <section className="ws-card" aria-labelledby="erp-snapshot-heading">
          <h2 id="erp-snapshot-heading">ERP snapshot validation</h2>
          <p>
            Upload a <code>twinflow.erp/1</code> JSON snapshot exported by your
            mapper. TwinFlow checks source records, references, and planning
            constraints against the active profile.
          </p>
          <p>
            Use the schema to build a mapper for Blackarc Core ERP or another
            ERP. Validation produces a provisional report and does not change
            your ERP.
          </p>
          <form
            onSubmit={(event) => {
              event.preventDefault();
              if (file) validate.mutate(file);
            }}
          >
            <label className="ws-field">
              ERP snapshot JSON
              <input
                type="file"
                accept=".json,application/json"
                disabled={validate.isPending}
                onChange={(event) => {
                  setFile(event.target.files?.[0] ?? null);
                  setIssuePage(0);
                  validate.reset();
                }}
              />
            </label>
            <button
              className="ws-button primary"
              disabled={!file || validate.isPending}
            >
              {validate.isPending ? "Validating…" : "Validate snapshot"}
            </button>
            {validate.error && (
              <p role="alert">
                {validate.error instanceof SyntaxError
                  ? "The file contains invalid JSON."
                  : validate.error.message}
              </p>
            )}
          </form>
        </section>
        <section
          className="ws-card"
          aria-labelledby="integration-contracts-heading"
        >
          <h2 id="integration-contracts-heading">Planning engines</h2>
          {capabilities.isPending && (
            <p role="status">Loading solver registry…</p>
          )}
          {capabilities.isError && (
            <p role="alert">
              {capabilities.data
                ? "Showing the last loaded solver registry. Refresh failed."
                : "Solver registry is unavailable."}{" "}
              <button
                className="ws-linkbtn"
                onClick={() => void capabilities.refetch()}
              >
                Retry
              </button>
            </p>
          )}
          {capabilities.data && (
            <>
              <dl className="ws-contract-facts">
                <dt>Deployment mode</dt>
                <dd>{capabilities.data.mode}</dd>
                <dt>Portfolio solving</dt>
                <dd>
                  {capabilities.data.portfolio_available
                    ? "Available"
                    : "Unavailable"}
                </dd>
                <dt>Production writeback</dt>
                <dd>
                  {capabilities.data.production_writeback
                    ? "Available"
                    : "Unavailable"}
                </dd>
              </dl>
              <h3>Registered solvers</h3>
              {capabilities.data.solvers.length ? (
                <ul className="ws-activity-list">
                  {capabilities.data.solvers.map((solver) => (
                    <li key={solver.name}>
                      <code>{solver.name}</code>
                      <span>{solver.family}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p>No solvers are registered on this server.</p>
              )}
            </>
          )}
        </section>
      </div>
      {report && (
        <section className="ws-card" aria-labelledby="erp-validation-heading">
          <div className="ws-card-heading">
            <h2 id="erp-validation-heading">Provisional validation report</h2>
            <button
              className="ws-button"
              onClick={() =>
                download("erp-validation.json", JSON.stringify(report, null, 2))
              }
            >
              <Icon name="down" size={15} /> Export report
            </button>
          </div>
          <p role="status">
            {report.hard_count} blocking{" "}
            {report.hard_count === 1 ? "issue" : "issues"} · {report.soft_count}{" "}
            {report.soft_count === 1 ? "warning" : "warnings"}
          </p>
          {report.hard_count + report.soft_count > report.issues.length && (
            <p>
              The server returned {report.issues.length} of{" "}
              {report.hard_count + report.soft_count} issues.
            </p>
          )}
          {report.snapshot_digest && (
            <dl className="ws-contract-facts">
              <dt>Snapshot digest</dt>
              <dd>
                <code>{report.snapshot_digest}</code>
              </dd>
            </dl>
          )}
          {file &&
            report.snapshot_digest &&
            report.hard_count === 0 &&
            capabilities.data?.portfolio_available && (
              <ErpBaseline
                key={JSON.stringify([serviceSession(), report.snapshot_digest])}
                file={file}
                digest={report.snapshot_digest}
              />
            )}
          {report.issues.length > 0 && (
            <>
              <div
                className="ws-issues-table"
                role="region"
                aria-label="Validation issues"
                tabIndex={0}
              >
                <table>
                  <thead>
                    <tr>
                      <th scope="col">Severity</th>
                      <th scope="col">Issue</th>
                      <th scope="col">Source row</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.issues
                      .slice(firstIssue, firstIssue + ISSUE_PAGE)
                      .map((issue, index) => (
                        <tr key={firstIssue + index}>
                          <td>
                            <span className="ws-badge">
                              {issue.severity === "hard"
                                ? "Blocking"
                                : "Warning"}
                            </span>
                          </td>
                          <td>
                            {issue.message}
                            <small>
                              <code>{issue.code}</code> ·{" "}
                              <code>{issue.path}</code>
                            </small>
                          </td>
                          <td>
                            {issue.lineage ? (
                              <>
                                <code>{issue.lineage.table}</code>
                                <small>{issue.lineage.key.join(" / ")}</small>
                              </>
                            ) : (
                              "—"
                            )}
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              {report.issues.length > ISSUE_PAGE && (
                <div className="ws-actions ws-issue-pages">
                  <button
                    className="ws-button"
                    disabled={issuePage === 0}
                    onClick={() => setIssuePage(issuePage - 1)}
                  >
                    Previous
                  </button>
                  <span aria-live="polite">
                    {firstIssue + 1}–
                    {Math.min(firstIssue + ISSUE_PAGE, report.issues.length)} of{" "}
                    {report.issues.length} listed issues
                  </span>
                  <button
                    className="ws-button"
                    disabled={firstIssue + ISSUE_PAGE >= report.issues.length}
                    onClick={() => setIssuePage(issuePage + 1)}
                  >
                    Next
                  </button>
                </div>
              )}
            </>
          )}
        </section>
      )}
      {!portfolio && <ErpPortfolio key={serviceSession()} />}
      <div className="ws-overview-grid">
        <Registry kind="modules" title="Registered modules" />
        <Registry kind="adapters" title="Registered adapters" />
      </div>
    </div>
  );
}

function Registry({
  kind,
  title,
}: {
  kind: "modules" | "adapters";
  title: string;
}) {
  const registry = useQuery({
    queryKey: ["registry", kind],
    queryFn: () => workspaceApi.registry(kind),
  });
  return (
    <section className="ws-card">
      <h2>{title}</h2>
      {registry.isPending && <p role="status">Loading {kind}…</p>}
      {registry.isError && (
        <p role="alert">
          {registry.data ? "Refresh failed." : "Registry unavailable."}{" "}
          <button
            className="ws-linkbtn"
            onClick={() => void registry.refetch()}
          >
            Retry
          </button>
        </p>
      )}
      {registry.data && (
        <dl className="ws-contract-facts">
          {Object.entries(registry.data).map(([key, names]) => (
            <div key={key} className="ws-contract-fact">
              <dt>
                {key.charAt(0).toUpperCase() + key.slice(1).replace(/_/g, " ")}
              </dt>
              <dd>{names.join(", ") || "None registered"}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

function Connection({ mcp }: { mcp: string }) {
  const cache = useQueryClient();
  const [token, setToken] = useState("");
  const connect = useMutation({
    mutationFn: () => workspaceApi.health(token),
    onSuccess: async (status) => {
      setServiceToken(token);
      setToken("");
      cache.setQueryData(["service-health"], status);
      await cache.invalidateQueries();
    },
  });
  const endpoint = location.origin;
  const example = `#!/usr/bin/env bash
set -euo pipefail
base_url="${endpoint}"
auth=()
if [[ -n "${"$"}{TWINFLOW_TOKEN:-}" ]]; then
  auth=(-H "Authorization: Bearer $TWINFLOW_TOKEN")
fi

# Discover engines and download the ERP schema.
curl -fsS "${"$"}{auth[@]}" "$base_url/api/workspace/planning/capabilities"
curl -fsS "${"$"}{auth[@]}" "$base_url/api/workspace/erp/schema"

# An ERP mapper provides the request JSON with a top-level "snapshot" field.
curl -fsS "${"$"}{auth[@]}" -H 'Content-Type: application/json' \\
  --data-binary @erp-validation-request.json "$base_url/api/workspace/erp/validate"
`;
  return (
    <>
      <div className="ws-overview-grid">
        <section className="ws-card" aria-labelledby="integration-api-heading">
          <h2 id="integration-api-heading">API &amp; agent access</h2>
          <dl className="ws-contract-facts">
            <dt>API base URL</dt>
            <dd>
              <code>{endpoint}/api/workspace</code>
            </dd>
            <dt>Streamable HTTP MCP</dt>
            <dd>{mcp === "available" ? <code>{endpoint}/mcp</code> : mcp}</dd>
          </dl>
          <ContractDownloads />
        </section>
        <form
          className="ws-card"
          onSubmit={(event) => {
            event.preventDefault();
            connect.mutate();
          }}
        >
          <h2>Authenticate this tab</h2>
          <p>
            Enter a service token if your administrator configured access
            control. The token stays in memory for this tab. Sign in again after
            a reload or when you open a new tab.
          </p>
          <label className="ws-field">
            Service token
            <input
              type="password"
              autoComplete="off"
              disabled={connect.isPending}
              value={token}
              onChange={(event) => {
                setToken(event.target.value);
                connect.reset();
              }}
            />
          </label>
          <button className="ws-button primary" disabled={connect.isPending}>
            {connect.isPending ? "Checking…" : "Connect workspace"}
          </button>
          {connect.isSuccess && (
            <p role="status">Connected to the workspace.</p>
          )}
          {connect.error && <p role="alert">{connect.error.message}</p>}
        </form>
      </div>
      <details className="ws-card ws-adapter-card">
        <summary>Agent validation example</summary>
        <div className="ws-card-heading">
          <button
            className="ws-button"
            onClick={() =>
              download("twinflow-agent-example.sh", example, "text/plain")
            }
          >
            <Icon name="down" size={15} /> Export example
          </button>
        </div>
        <pre className="ws-source">{example}</pre>
      </details>
    </>
  );
}
