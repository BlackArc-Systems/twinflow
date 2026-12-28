import { useQuery } from "@tanstack/react-query";
import type { ForecastResults as Published } from "../process/forecast/types";
import type { ForecastResults as Native } from "../process/types";
import { projectsApi, runsApi, type RunJob } from "./api";
import { navigate, routeHref, type Route } from "./routes";
import { keys } from "./scope";
import { WorkspaceLink } from "./WorkspaceLink";

type Order = {
  id: string;
  label: string;
  due: string | null;
  p50: string | null;
  p90: string | null;
  risk: number | null;
  scenario?: string;
  constraint?: string;
  reason?: string;
};

function risks(
  forecast: Published["forecast"] | Native["forecast"],
): Order[] | null {
  if (!forecast) return null;
  let rows: Order[];
  if ("scenarios" in forecast && Array.isArray(forecast.scenarios)) {
    if (!forecast.scenarios.length) return null;
    rows = forecast.scenarios.flatMap((s) =>
      s.jobs
        .filter((job) =>
          job.status != null
            ? ["at_risk", "late", "not_done"].includes(job.status)
            : job.due_days != null &&
              (job.late_chance == null || job.late_chance >= 0.2),
        )
        .map((job) => ({
          id: job.job,
          label: job.job,
          scenario: s.scenario,
          due: job.due_date,
          p50: job.finish_p50_date,
          p90: job.finish_p90_date,
          risk: job.late_chance,
        })),
    );
  } else if ("jobs" in forecast && Array.isArray(forecast.jobs)) {
    rows = forecast.jobs
      .filter((job) => ["at_risk", "late", "not_done"].includes(job.status))
      .map((job) => ({
        id: job.id,
        label: job.label,
        due: job.due,
        p50: job.finish.p50,
        p90: job.finish.p90,
        risk: job.late_chance,
        constraint: [job.step_label, job.lane_label]
          .filter(Boolean)
          .join(" · "),
        reason: job.reason,
      }));
  } else return null;
  return rows.sort(
    (a, b) =>
      (b.risk ?? -1) - (a.risk ?? -1) ||
      (a.due ?? "~").localeCompare(b.due ?? "~") ||
      a.id.localeCompare(b.id),
  );
}

const percent = (risk: number | null) =>
  risk == null
    ? "Risk unknown"
    : risk.toLocaleString(undefined, {
        style: "percent",
        maximumFractionDigits: 1,
      }) + " late risk";
const dates = (row: Order) => (
  <>
    Due {row.due ?? "unknown"} · P50 {row.p50 ?? "unknown"} · P90{" "}
    {row.p90 ?? "unknown"}
  </>
);
const pageSize = 6;

export function ForecastRisks({
  project,
  params,
}: {
  project: string;
  params: Route["params"];
}) {
  const baseline = useQuery({
    queryKey: keys.queue("baseline", project),
    queryFn: async () => {
      const { rows } = await runsApi.list({
        project,
        request: "forecast",
        status: "done",
        whatif: "none",
        limit: 1,
      });
      const latest = rows[0];
      if (
        latest &&
        (latest.request !== "forecast" ||
          latest.project !== project ||
          latest.whatif ||
          latest.status !== "done")
      )
        throw new Error("Unverified baseline");
      return latest ?? null;
    },
    refetchInterval: 30000,
    retry: false,
  });
  const id = params.baseline || baseline.data?.id;
  const run = useQuery({
    queryKey: keys.run(id),
    queryFn: () => runsApi.get<Published | Native>(id!),
    enabled: !!id,
    retry: false,
  });
  const model = useQuery({
    queryKey: keys.project(project),
    queryFn: () => projectsApi.get(project),
    retry: false,
    refetchInterval: 30000,
  });
  const current = (
    <WorkspaceLink
      className="ws-link"
      href={routeHref("new-run", { project, request: "forecast" })}
    >
      Forecast current work
    </WorkspaceLink>
  );
  if (baseline.isError || (id && run.isError))
    return (
      <p role="alert">
        Forecast evidence unavailable.{" "}
        <button
          className="ws-linkbtn"
          onClick={() =>
            void (baseline.isError ? baseline.refetch() : run.refetch())
          }
        >
          Retry forecast
        </button>
      </p>
    );
  if (baseline.isPending || (id && run.isPending))
    return <p role="status">Checking forecast evidence…</p>;
  if (!id)
    return <p>No completed baseline forecast for this project. {current}</p>;
  const job = run.data;
  if (
    !job ||
    job.project !== project ||
    job.id !== id ||
    job.whatif ||
    job.status !== "done" ||
    job.result?.request !== "forecast"
  )
    return (
      <p role="alert">
        This baseline cannot be verified for this project. {current}
      </p>
    );
  const forecast = job.result.forecast;
  const rows = risks(forecast);
  const asOf = job.state_as_of ?? forecast?.as_of;
  const sourceConfig = job.result.inputs?.config;
  const config =
    job.config_version ??
    (sourceConfig &&
    typeof sourceConfig === "object" &&
    "version" in sourceConfig
      ? sourceConfig.version
      : undefined);
  const stale =
    baseline.data?.id !== id ||
    (!!model.data &&
      ((!!asOf &&
        !!model.data.state_as_of &&
        model.data.state_as_of !== asOf) ||
        (!!config && config !== model.data.imported?.config_version)));
  const selected = rows?.find(
    (row) =>
      row.id === params.order &&
      (row.scenario ?? "") === (params.scenario ?? ""),
  );
  const count = rows?.length ?? 0;
  const start = Math.min(
    Math.max(0, Number.parseInt(params.offset, 10) || 0),
    Math.max(0, count - 1),
  );
  const queue = { project, queue: "risks", baseline: id };
  return (
    <div className="ws-risk">
      <div className="ws-queue-links">
        <strong>Baseline · {asOf ? "As of " + asOf : "Date unknown"}</strong>
        <WorkspaceLink
          className="ws-link"
          href={routeHref("run-result", { id })}
        >
          Source run {id}
        </WorkspaceLink>
      </div>
      {stale && (
        <p role="alert">
          Historical forecast. The baseline, setup or project date has changed.{" "}
          {current}
        </p>
      )}
      {!stale && (
        <p>
          {model.isError
            ? "Current project inputs unavailable."
            : "Feed freshness unverified."}{" "}
          <WorkspaceLink className="ws-link" href={routeHref("data")}>
            Check operational data
          </WorkspaceLink>
        </p>
      )}
      {params.order ? (
        selected ? (
          <OrderEvidence
            row={selected}
            job={job}
            project={project}
            allowChanges={!stale && model.isSuccess}
            changes={model.data?.whatifs ?? []}
          />
        ) : (
          <p role="alert">
            This order is unavailable in the selected forecast.
          </p>
        )
      ) : !rows ? (
        <p role="alert">Order risks are unavailable in this run. {current}</p>
      ) : !rows.length ? (
        <p>No forecast risks reported for this baseline.</p>
      ) : (
        <>
          <ul className="ws-activity-list">
            {rows.slice(start, start + pageSize).map((row) => (
              <li key={JSON.stringify([row.scenario, row.id])}>
                <span className="ws-queue-kind">{percent(row.risk)}</span>
                <div>
                  <strong>{row.label}</strong>
                  <small>{dates(row)}</small>
                  <small>{row.constraint ?? row.scenario}</small>
                </div>
                <WorkspaceLink
                  className="ws-link"
                  href={routeHref("overview", {
                    ...queue,
                    order: row.id,
                    scenario: row.scenario,
                  })}
                >
                  Inspect {row.id}
                </WorkspaceLink>
              </li>
            ))}
          </ul>
          {count > pageSize && (
            <div className="ws-queue-links">
              <button
                className="ws-linkbtn"
                disabled={!start}
                onClick={() =>
                  navigate("overview", {
                    ...queue,
                    offset: String(Math.max(0, start - pageSize)),
                  })
                }
              >
                Previous risks
              </button>
              {start + 1}–{Math.min(start + pageSize, count)} of {count}
              <button
                className="ws-linkbtn"
                disabled={start + pageSize >= count}
                onClick={() =>
                  navigate("overview", {
                    ...queue,
                    offset: String(start + pageSize),
                  })
                }
              >
                Next risks
              </button>
            </div>
          )}
        </>
      )}
      {params.order && (
        <WorkspaceLink
          className="ws-link"
          href={routeHref("overview", { project, queue: "risks" })}
        >
          All current risks
        </WorkspaceLink>
      )}
    </div>
  );
}

function OrderEvidence({
  row,
  job,
  project,
  allowChanges,
  changes,
}: {
  row: Order;
  job: RunJob<Published | Native>;
  project: string;
  allowChanges: boolean;
  changes: { id: string; label: string; does: string }[];
}) {
  const forecast = job.result?.forecast;
  const available =
    forecast && "what_ifs" in forecast
      ? forecast.what_ifs.map((x) => ({
          id: x.whatif,
          label: x.label,
          does: x.does,
          run: x.run_id,
          summary: x.sentence,
        }))
      : changes.map((x) => ({ ...x, run: null, summary: null }));
  const backlog =
    forecast && "scenarios" in forecast
      ? forecast.scenarios.find((s) => s.scenario === row.scenario)?.backlog
      : undefined;
  return (
    <section aria-label="Order evidence">
      <h3>{row.label}</h3>
      <strong>
        {dates(row)} · {percent(row.risk)}
      </strong>
      <p>
        P50 and P90 are simulated finish dates. Half the trials finish by P50
        and nine in ten by P90.
      </p>
      {row.constraint && <strong>{row.constraint}</strong>}
      <p>
        {row.reason || "No individual constraint was recorded for this order."}
      </p>
      {!!backlog?.length && (
        <details>
          <summary>Work waiting across {row.scenario}</summary>
          <ul>
            {backlog.map((x) => (
              <li key={x.resource}>
                {x.label} · {x.hours} hours
              </li>
            ))}
          </ul>
        </details>
      )}
      <h3>Test a change</h3>
      {!available.length && (
        <p>No saved changes available for this forecast.</p>
      )}
      <ul className="ws-activity-list">
        {available.map((c) => (
          <li key={c.id}>
            <strong>{c.label}</strong>
            <div>
              {c.does}
              <small>{c.summary}</small>
            </div>
            {c.run ? (
              <WorkspaceLink
                className="ws-link"
                href={routeHref("compare", {
                  ids: [job.id, c.run],
                  base: job.id,
                })}
              >
                Compare {c.label}
              </WorkspaceLink>
            ) : allowChanges ? (
              <WorkspaceLink
                className="ws-link"
                href={routeHref("new-run", {
                  project,
                  request: "forecast",
                  whatif: c.id,
                  source: job.id,
                })}
              >
                Test {c.label}
              </WorkspaceLink>
            ) : (
              <span>Verify current inputs first</span>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
