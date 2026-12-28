import { keys } from "./scope";
import { useQuery } from "@tanstack/react-query";
import { AnswerHero } from "../decision/AnswerHero";
import { Card, Section } from "../decision/primitives";
import type { ForecastResults } from "../process/types";
import type { ProcessViewLinks } from "../process/links";
import { projectsApi } from "./api";
import { ResultPage } from "./ResultPage";
import { WorkspaceLink } from "./WorkspaceLink";

/** The engine returns per-scenario forecasts. Rich published reports have a
 * different shape with suggested changes and explanatory text. */
export function isScenarioForecast(result: unknown): result is ForecastResults {
  if (
    !result ||
    typeof result !== "object" ||
    !("request" in result) ||
    result.request !== "forecast"
  )
    return false;
  const { forecast } = result as ForecastResults;
  return (
    Array.isArray(forecast?.scenarios) || (!forecast && "scenarios" in result)
  );
}

const dateOrDays = (date: string | null, days: number | null) =>
  date ?? (days == null ? "Unavailable" : `${days} workdays`);

export function ScenarioForecast({
  result,
  project,
  links,
}: {
  result: ForecastResults;
  project: string | null;
  links: ProcessViewLinks;
}) {
  const model = useQuery({
    queryKey: keys.project(project),
    queryFn: () => projectsApi.get(project!),
    enabled: !!project,
  });
  const scenarios = result.forecast?.scenarios ?? [];
  const asOf = result.forecast?.as_of;
  return (
    <ResultPage
      view="forecast"
      title="Forecast"
      project={model.data?.label ?? project ?? "Process"}
      scope={asOf ? "As of " + asOf : "Forecast"}
      sections={[
        { id: "decision", label: "Forecast" },
        { id: "jobs", label: "Open work" },
        { id: "whatifs", label: "What-ifs" },
      ]}
      hero={
        <AnswerHero
          eyebrow={asOf ? "Forecast · As of " + asOf : "Forecast"}
          headline={
            result.headline ||
            scenarios[0]?.headline ||
            "No forecast is available."
          }
          lede="Median and P90 show the 50th and 90th percentiles of simulated finish times."
        />
      }
    >
      <Section
        id="jobs"
        eyebrow="Open work"
        question="Which jobs may miss their due dates?"
      >
        {result.problems?.map((p, i) => (
          <p key={i}>
            {p.words} {p.fix}
          </p>
        ))}
        {result.warnings?.map((warning, i) => (
          <p key={i}>{warning}</p>
        ))}
        {scenarios.map((s) => (
          <Card key={s.scenario} question={s.scenario} sub={s.sentence}>
            <div className="ws-issues-table">
              <table aria-label={`Forecast for ${s.scenario}`}>
                <thead>
                  <tr>
                    <th>Job</th>
                    <th>Due</th>
                    <th>Median finish</th>
                    <th>P90 finish</th>
                    <th>Late risk</th>
                  </tr>
                </thead>
                <tbody>
                  {s.jobs.map((j) => (
                    <tr key={j.job}>
                      <th scope="row">{j.job}</th>
                      <td>{dateOrDays(j.due_date, j.due_days)}</td>
                      <td>
                        {dateOrDays(j.finish_p50_date, j.finish_p50_days)}
                      </td>
                      <td>
                        {dateOrDays(j.finish_p90_date, j.finish_p90_days)}
                      </td>
                      <td>
                        {j.late_chance == null
                          ? "Unknown"
                          : j.late_chance.toLocaleString(undefined, {
                              style: "percent",
                              maximumFractionDigits: 1,
                            })}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {s.backlog.length > 0 && (
              <details>
                <summary>Work waiting by resource</summary>
                <ul>
                  {s.backlog.map((row) => (
                    <li key={row.resource}>
                      {row.label} · {row.hours} hours
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </Card>
        ))}
      </Section>
      <Section
        id="whatifs"
        eyebrow="What-ifs"
        question="Which change should we test?"
        hint="Choose a current project change to compare against a new baseline. Review the inputs before running."
      >
        {project && model.isPending && (
          <p role="status">Checking saved changes…</p>
        )}
        {model.isError && (
          <p role="alert">Saved changes could not be loaded.</p>
        )}
        {(!project || model.data?.whatifs.length === 0) && (
          <p>No saved changes are available.</p>
        )}
        {result.forecast &&
          model.data?.whatifs.map((change) => (
            <Card key={change.id} question={change.label} sub={change.does}>
              {links.newRun && (
                <WorkspaceLink
                  className="tf-btn"
                  href={links.newRun({
                    request: "forecast",
                    whatif: change.id,
                  })}
                >
                  Run it
                </WorkspaceLink>
              )}
            </Card>
          ))}
      </Section>
    </ResultPage>
  );
}
