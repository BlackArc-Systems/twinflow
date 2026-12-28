// "How do the runs differ?": one row per number, one column per run. The compare-with
// column is tinted and tagged and has no pills. First column sticky; scrolls inside.
import { routeHref } from "../routes";
import { WorkspaceLink } from "../WorkspaceLink";
import type { Compare } from "../api";
import { day } from "../projects/words";
import { cellValue, deltaPill } from "./deltas";

const running = (status: string) => status === "running" || status === "queued";

export function CompareTable(props: {
  compare: Compare;
  base: string;
  flagged: Set<string>;
}) {
  const { compare, base, flagged } = props;
  return (
    <div className="ws-box">
      <div
        className="ws-cmp-scroll"
        tabIndex={0}
        role="region"
        aria-label="Runs side by side"
      >
        <table className="ws-cmp">
          <thead>
            <tr>
              <th scope="col">
                <span className="ws-sr">Number</span>
              </th>
              {compare.runs.map((r) => (
                <th
                  key={r.id}
                  scope="col"
                  className={r.id === base ? "base" : ""}
                >
                  {r.label}
                  {r.id === base && (
                    <span className="ws-tag pick">Compare with this</span>
                  )}
                  <small>
                    {r.state_as_of
                      ? `From ${day(r.state_as_of)}`
                      : "A normal month"}{" "}
                    · {r.runs} test runs · seed {r.seed}
                  </small>
                  <small>
                    {r.config_version && "Setup " + r.config_version + " · "}
                    <WorkspaceLink
                      className="ws-evidence-source"
                      href={routeHref("run-result", { id: r.id })}
                    >
                      Run {r.id}
                    </WorkspaceLink>
                  </small>
                  {running(r.status) && (
                    <span className="ws-st run">Running</span>
                  )}
                  {flagged.has(r.id) && (
                    <span className="ws-flag">
                      <span aria-hidden="true">▲ </span>Not a like-for-like run
                    </span>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {compare.metrics.map((m) => (
              <tr key={m.id}>
                <th scope="row">
                  {m.label}
                  {m.missing && <small>{m.missing}</small>}
                </th>
                {compare.runs.map((r) => {
                  const cls = r.id === base ? "base" : "";
                  if (running(r.status))
                    return (
                      <td key={r.id} className={`na ${cls}`}>
                        Running
                      </td>
                    );
                  const value = cellValue(m, r.id);
                  if (!value)
                    return (
                      <td key={r.id} className={`na ${cls}`}>
                        Not in this run
                      </td>
                    );
                  const pill = deltaPill(m, r.id, base);
                  return (
                    <td key={r.id} className={cls}>
                      <WorkspaceLink
                        className="ws-big ws-evidence-source"
                        href={routeHref("run-result", { id: r.id })}
                      >
                        {value.big}
                        {value.small && <small> {value.small}</small>}
                        <span className="ws-sr">
                          {" "}
                          · Open {m.label} evidence for {r.label} · {r.id}
                        </span>
                      </WorkspaceLink>
                      {pill && (
                        <span className={`tf-pill tf-${pill.tone}`}>
                          {pill.words}
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
