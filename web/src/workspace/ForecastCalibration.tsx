import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { AnswerHero } from "../decision/AnswerHero";
import { Card, Section } from "../decision/primitives";
import {
  download,
  readJsonObject,
  request,
  serviceSession,
} from "./clients/transport";
import { ResultPage } from "./ResultPage";
import { routeHref } from "./routes";
import { WorkspaceLink } from "./WorkspaceLink";

interface CalibrationRecord {
  id: string;
  schema_version: "twinflow.calibration/1";
  assessment: {
    status: "unsupported" | "provisional" | "stale" | "awaiting_review";
    reasons: string[];
    assessed_at: string;
    valid_until: string;
    outcome_coverage: number;
    interval_coverage: number | null;
    policy: {
      site_id: string;
      decision_family: string;
      model_revision: string;
      policy_revision: string;
    };
    scores: { scored_count: number; forecast_count: number };
  };
}

const statusLabel = {
  unsupported: "Unsupported holdout",
  provisional: "Provisional",
  stale: "Stale",
  awaiting_review: "Awaiting review",
} as const;

const reasons: Record<string, string> = {
  no_forecasts_for_site_model_and_holdout:
    "No forecasts matched the site, decision family, model and holdout.",
  insufficient_mature_outcomes:
    "Too few outcomes were available by the cutoff.",
  outcome_coverage_below_policy:
    "Outcome coverage was below the policy threshold.",
  bias_above_policy_or_unmeasured:
    "Bias was above the policy threshold or could not be measured.",
  tail_error_above_policy_or_unmeasured:
    "P90 error was above the policy threshold or could not be measured.",
  interval_coverage_below_policy_or_unmeasured:
    "Interval coverage or the number of matched intervals was below policy.",
  paired_baseline_below_policy_or_unmeasured:
    "The gain over the baseline or the number of matched baseline outcomes was below policy.",
  calibration_expired: "The report had expired at the assessment time.",
};
const endpoint = "/data/calibrations";
const percent = new Intl.NumberFormat(undefined, {
  style: "percent",
  maximumFractionDigits: 1,
});
const timestamp = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "long",
  timeZone: "UTC",
});

export function ForecastCalibration({
  example,
}: {
  example?: Record<string, unknown>;
}) {
  const [file, setFile] = useState<File>();
  const save = useMutation({
    mutationFn: async (source: File | Record<string, unknown>) =>
      request<CalibrationRecord>(
        endpoint,
        await readJsonObject(source, "calibration request"),
      ),
  });
  return (
    <Section
      id="calibration"
      eyebrow="Forecast calibration"
      question="How did the model perform on the holdout?"
      hint="The saved report includes the dated forecasts, observed outcomes, and policy for one site, decision family, and model revision."
    >
      <Card>
        <div className="ws-actions">
          {example && (
            <button
              className="ws-button"
              disabled={save.isPending}
              onClick={() => {
                setFile(undefined);
                save.mutate(example);
              }}
            >
              Assess calibration example
            </button>
          )}
          <label className="ws-field">
            Calibration request JSON
            <input
              type="file"
              accept=".json,application/json"
              disabled={save.isPending}
              onChange={(event) => {
                save.reset();
                setFile(event.currentTarget.files?.[0]);
                event.currentTarget.value = "";
              }}
            />
          </label>
        </div>
        {file && (
          <div className="ws-actions">
            <span>{file.name}</span>
            <button
              className="ws-button primary"
              disabled={save.isPending || save.isSuccess}
              onClick={() => save.mutate(file)}
            >
              Assess and save report
            </button>
          </div>
        )}
        {save.isPending && <p role="status">Assessing the holdout…</p>}
        {save.error && (
          <p role="alert">
            {save.error instanceof SyntaxError
              ? "The calibration file is not valid JSON."
              : save.error.message}
          </p>
        )}
        {save.data && (
          <>
            <p role="status">Calibration report saved.</p>
            <CalibrationEvidence data={save.data} />
            <WorkspaceLink
              className="ws-button"
              href={routeHref("data", { calibration: save.data.id })}
            >
              Open saved calibration report
            </WorkspaceLink>
          </>
        )}
      </Card>
    </Section>
  );
}

export function SavedCalibration({ id }: { id: string }) {
  const report = useQuery({
    queryKey: ["forecast-calibration", serviceSession(), id],
    queryFn: async () => {
      if (!/^cal-[a-f0-9]{64}$/.test(id)) {
        throw new Error("This calibration report link is invalid.");
      }
      const data = await request<CalibrationRecord>(
        `${endpoint}/${encodeURIComponent(id)}`,
      );
      if (data.id !== id || data.schema_version !== "twinflow.calibration/1") {
        throw new Error(
          "The service did not return the requested calibration report version.",
        );
      }
      return data;
    },
    retry: false,
    gcTime: 0,
  });
  return (
    <ResultPage
      view="data"
      title="Forecast calibration"
      project="Your workspace"
      scope="Saved assessment"
      sections={[{ id: "calibration", label: "Assessment" }]}
      hero={
        <AnswerHero
          eyebrow="FORECAST CALIBRATION"
          headline="Saved holdout assessment"
        />
      }
    >
      <Section
        id="calibration"
        eyebrow="Assessment"
        question="What was the assessment?"
      >
        {report.isPending && <p role="status">Loading calibration report…</p>}
        {report.error && <p role="alert">{report.error.message}</p>}
        {report.isSuccess && (
          <Card>
            <CalibrationEvidence data={report.data} />
          </Card>
        )}
      </Section>
    </ResultPage>
  );
}

function CalibrationEvidence({ data }: { data: CalibrationRecord }) {
  const assessment = data.assessment;
  const { policy, scores } = assessment;
  return (
    <section aria-label="Calibration evidence">
      <p>Status at assessment</p>
      <h3>{statusLabel[assessment.status]}</h3>
      {assessment.status === "awaiting_review" && (
        <p>
          The holdout met the supplied criteria. Review and sign-off are still
          required.
        </p>
      )}
      {assessment.status !== "stale" &&
        new Date(assessment.valid_until).getTime() < Date.now() && (
          <p>
            The validity window has ended. Reassess before using this result.
          </p>
        )}
      <p>
        {policy.site_id} · {policy.decision_family} · Model{" "}
        {policy.model_revision} · Policy {policy.policy_revision}
      </p>
      <dl>
        <dt>Assessment time</dt>
        <dd>
          <time dateTime={assessment.assessed_at}>
            {timestamp.format(new Date(assessment.assessed_at))}
          </time>
        </dd>
        <dt>Valid through</dt>
        <dd>
          <time dateTime={assessment.valid_until}>
            {timestamp.format(new Date(assessment.valid_until))}
          </time>
        </dd>
        <dt>Scored forecasts</dt>
        <dd>
          {scores.scored_count} of {scores.forecast_count}
        </dd>
        <dt>Outcome coverage</dt>
        <dd>{percent.format(assessment.outcome_coverage)}</dd>
        <dt>Interval coverage</dt>
        <dd>
          {assessment.interval_coverage === null
            ? "Unavailable"
            : percent.format(assessment.interval_coverage)}
        </dd>
      </dl>
      {!!assessment.reasons.length && (
        <ul>
          {assessment.reasons.map((reason) => (
            <li key={reason}>{reasons[reason] ?? reason}</li>
          ))}
        </ul>
      )}
      <button
        className="ws-button"
        onClick={() =>
          download("forecast-calibration.json", JSON.stringify(data, null, 2))
        }
      >
        Export calibration evidence
      </button>
    </section>
  );
}
