import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Section, Card } from "../decision/primitives";
import { AnswerHero } from "../decision/AnswerHero";
import { ResultPage } from "./ResultPage";
import { WorkspaceLink } from "./WorkspaceLink";
import { routeHref } from "./routes";
import { download, readJsonObject, serviceSession } from "./clients/transport";
import { createDemand, loadDemand, type DemandRecord } from "./clients/demand";
import "./demand.css";

export function DemandForecast({
  example,
}: {
  example?: Record<string, unknown>;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [source, setSource] = useState<File | Record<string, unknown>>();
  const save = useMutation({
    mutationFn: async (value: File | Record<string, unknown>) =>
      createDemand(await readJsonObject(value, "demand forecast")),
  });
  return (
    <Section
      id="demand"
      eyebrow="Demand forecast"
      question="How much will each site need?"
      hint="Use daily demand history by site and item. This saves a forecast for review without placing orders or changing inventory."
    >
      <Card className="ws-demand">
        <div className="ws-actions">
          {example && (
            <button
              className="ws-button"
              disabled={save.isPending}
              onClick={() => {
                save.reset();
                if (input.current) input.current.value = "";
                setSource(example);
              }}
            >
              Use demand example
            </button>
          )}
          <label className="ws-field">
            Demand forecast JSON
            <input
              ref={input}
              type="file"
              disabled={save.isPending}
              accept=".json,application/json"
              onChange={(e) => {
                save.reset();
                setSource(e.target.files?.[0]);
              }}
            />
          </label>
        </div>
        {source && (
          <p>
            {source instanceof File
              ? source.name
              : "Example · " + source.revision + " · " + source.method}
          </p>
        )}
        <button
          className="ws-button primary"
          disabled={!source || save.isPending || save.isSuccess}
          onClick={() => source && save.mutate(source)}
        >
          {save.isPending ? "Saving forecast…" : "Save demand forecast"}
        </button>
        {save.error && (
          <p role="alert">
            {save.error instanceof SyntaxError
              ? "The forecast file is not valid JSON."
              : save.error.message}
          </p>
        )}
        {save.data && (
          <>
            <p role="status">Forecast saved. Revision {save.data.revision}.</p>
            <WorkspaceLink
              className="ws-button"
              href={routeHref("data", { demand: save.data.id })}
            >
              Open saved demand forecast
            </WorkspaceLink>
            <DemandEvidence data={save.data} />
          </>
        )}
      </Card>
    </Section>
  );
}

export function SavedDemand({ id }: { id: string }) {
  const saved = useQuery({
    queryKey: ["demand", serviceSession(), id],
    queryFn: () => loadDemand(id),
    gcTime: 0,
    retry: false,
  });
  return (
    <ResultPage
      view="data"
      title="Demand forecast"
      project="Your workspace"
      scope="Saved forecast"
      sections={[
        { id: "decision", label: "Forecast" },
        { id: "demand", label: "Daily totals" },
      ]}
      hero={
        <AnswerHero
          eyebrow="SAVED DEMAND FORECAST"
          headline="Demand by site and item"
          lede="Review daily estimates, planner overrides and totals in the same unit."
          actions={
            <WorkspaceLink
              className="ws-button"
              href={routeHref("data", { tab: "demand" })}
            >
              New demand forecast
            </WorkspaceLink>
          }
        />
      }
    >
      <Section
        id="demand"
        eyebrow="Daily totals"
        question="What changed after overrides?"
      >
        {saved.isPending && <p role="status">Loading forecast…</p>}
        {saved.error && <p role="alert">{saved.error.message}</p>}
        {saved.isSuccess && (
          <Card className="ws-demand">
            <DemandEvidence data={saved.data} />
          </Card>
        )}
      </Section>
    </ResultPage>
  );
}

function DemandEvidence({ data }: { data: DemandRecord }) {
  const [selected, setSelected] = useState(0);
  const row = data.series[selected];
  function total(
    level: DemandRecord["totals"][number]["level"],
    group: string | null,
  ) {
    return data.totals.find(
      (t) => t.level === level && t.group === group && t.unit === row.unit,
    )?.forecast;
  }
  const site = total("site", row.site_id),
    item = total("item", row.item_id),
    network = total("network", null);
  const changes = new Map(row.overrides.map((edit) => [edit.day, edit]));
  const score = row.holdout;
  return (
    <section aria-label="Demand evidence">
      <h3>Revision {data.revision}</h3>
      <p>
        History through {data.history_through} · {data.days.length} forecast
        days · {data.method.replace(/_/g, " ")}
      </p>
      <p>
        Forecast ID · <code>{data.id}</code>
      </p>
      <label className="ws-field">
        Site and item
        <select
          value={selected}
          onChange={(e) => setSelected(Number(e.target.value))}
        >
          {data.series.map((s, i) => (
            <option key={i} value={i}>
              {s.site_id} · {s.item_id} · {s.unit}
            </option>
          ))}
        </select>
      </label>
      {score ? (
        <p>
          Mean absolute error over {score.days} held-out days · Model{" "}
          {score.candidate_mae.toLocaleString()} {row.unit} · Naive baseline{" "}
          {score.naive_mae.toLocaleString()} {row.unit}. Lower is better.
        </p>
      ) : (
        <p>No holdout test for this series.</p>
      )}
      <p>
        All quantities in <strong>{row.unit}</strong>. Site, item and network
        totals include overrides and only combine matching units.
      </p>
      <div
        className="ws-issues-table"
        role="region"
        tabIndex={0}
        aria-label="Daily demand table"
      >
        <table aria-label="Daily demand">
          <thead>
            <tr>
              <th>Date</th>
              <th>Model</th>
              <th>Final</th>
              <th>Override owner and reason</th>
              <th>Site total</th>
              <th>Item total</th>
              <th>Network total</th>
            </tr>
          </thead>
          <tbody>
            {data.days.map((day, i) => {
              const edit = changes.get(day);
              return (
                <tr key={day}>
                  <th scope="row">{day}</th>
                  <td>{row.model_forecast[i]}</td>
                  <td>{row.forecast[i]}</td>
                  <td>{edit ? edit.owner + " · " + edit.reason : "—"}</td>
                  <td>{site?.[i] ?? "Unavailable"}</td>
                  <td>{item?.[i] ?? "Unavailable"}</td>
                  <td>{network?.[i] ?? "Unavailable"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <button
        className="ws-button"
        onClick={() =>
          download(data.id + ".json", JSON.stringify(data, null, 2))
        }
      >
        Export forecast JSON
      </button>
    </section>
  );
}
