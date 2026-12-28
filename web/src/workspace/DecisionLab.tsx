import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { download, workspaceApi, type SourceBatchReference } from "./api";
import { AnswerHero } from "../decision/AnswerHero";
import { Card, Section } from "../decision/primitives";
import { Icon } from "./Icons";
import { ResultPage } from "./ResultPage";
import { routeHref } from "./routes";
import { DemandForecast, SavedDemand } from "./DemandForecast";
import { serviceSession } from "./clients/transport";
import { WorkspaceLink } from "./WorkspaceLink";
import { ForecastCalibration, SavedCalibration } from "./ForecastCalibration";

export function DecisionLab({
  snapshotId,
  demandId,
  calibrationId,
}: {
  snapshotId?: string;
  demandId?: string;
  calibrationId?: string;
}) {
  if (demandId) return <SavedDemand id={demandId} key={serviceSession()} />;
  if (calibrationId)
    return <SavedCalibration id={calibrationId} key={serviceSession()} />;
  return <OperationalData snapshotId={snapshotId} key={serviceSession()} />;
}

function OperationalData({ snapshotId }: { snapshotId?: string }) {
  const [content, setContent] = useState("");
  const [knownAt, setKnownAt] = useState("");
  const [site, setSite] = useState("");
  const [profile, setProfile] = useState("");
  const [source, setSource] = useState("");
  const [maxAge, setMaxAge] = useState("");
  const ageSeconds = Number(maxAge) * 3600;
  const checkFreshness = !profile && (!!source.trim() || !!maxAge);
  const invalidRule =
    checkFreshness &&
    (!source.trim() ||
      !maxAge ||
      ageSeconds < 0 ||
      !Number.isFinite(ageSeconds));
  const fileRead = useRef(0);
  const [fileError, setFileError] = useState("");
  const contracts = useQuery({
    queryKey: ["tool-contracts"],
    queryFn: workspaceApi.contracts,
  });
  const retained = useQuery({
    queryKey: ["operational-snapshot", serviceSession(), snapshotId],
    queryFn: () => workspaceApi.operationalSnapshot(snapshotId!),
    enabled: !!snapshotId,
    retry: false,
  });
  const profiles =
    contracts.data?.operational_profiles?.filter(
      (item) => item.site_id === site.trim(),
    ) ?? [];
  const run = useMutation({
    mutationFn: async () => {
      const text = content.trim();
      const parsed = text.startsWith("[")
        ? JSON.parse(text)
        : text
            .split("\n")
            .filter(Boolean)
            .map((line) => JSON.parse(line));
      return workspaceApi.ingest(parsed);
    },
  });
  const snapshot = useMutation({
    mutationFn: () =>
      workspaceApi.snapshot(
        knownAt.trim() || new Date().toISOString(),
        checkFreshness
          ? [
              {
                name: source.trim(),
                source: source.trim(),
                maximum_age_seconds: ageSeconds,
              },
            ]
          : [],
        site.trim() || undefined,
        profile || undefined,
        !!knownAt.trim(),
      ),
  });
  function invalidateDraft() {
    // Detach both mutation observers, including imports still in flight.
    // Returning to an earlier draft must not revive its snapshot.
    fileRead.current++;
    run.reset();
    snapshot.reset();
    setFileError("");
  }
  const freshness = snapshot.data?.freshness.status ?? "unconfigured";
  const selectedSnapshot =
    snapshot.data ??
    (run.data || !retained.isSuccess ? undefined : retained.data);
  const result = selectedSnapshot ?? run.data;
  return (
    <ResultPage
      view="data"
      title="Operational data"
      project="Your workspace"
      scope="Source events and snapshots"
      sections={[
        { id: "decision", label: "Answer" },
        { id: "input", label: "Events" },
        { id: "result", label: "Result" },
        { id: "demand", label: "Demand forecast" },
        { id: "calibration", label: "Forecast calibration" },
      ]}
      hero={
        <AnswerHero
          eyebrow="CONNECT FACTS TO THE MODEL"
          headline="A clear view of what is known."
          lede="Retain source events. Reconcile corrections. Build an inspectable snapshot for your agent."
        />
      }
    >
      <Section id="input" eyebrow="Events" question="What facts do we have?">
        <div className="ws-two-column">
          <Card question="Import operational events">
            <div className="ws-actions">
              <button
                className="ws-button"
                disabled={!contracts.data?.event_example?.length}
                onClick={() => {
                  invalidateDraft();
                  setContent(
                    JSON.stringify(contracts.data!.event_example, null, 2),
                  );
                }}
              >
                Load example
              </button>
            </div>
            <label className="ws-field">
              Import JSON / JSONL
              <input
                type="file"
                accept=".json,.jsonl"
                onChange={async (event) => {
                  const file = event.target.files?.[0];
                  if (!file) return;
                  invalidateDraft();
                  const current = fileRead.current;
                  setContent("");
                  if (file.size > 5_242_880) {
                    setFileError("Choose a file smaller than 5 MB.");
                    return;
                  }
                  try {
                    const text = await file.text();
                    if (current === fileRead.current) setContent(text);
                  } catch {
                    if (current === fileRead.current)
                      setFileError("The file could not be read.");
                  }
                }}
              />
            </label>
            <label className="ws-field">
              Normalized source records
              <textarea
                className="ws-json-editor"
                rows={17}
                value={content}
                onChange={(event) => {
                  invalidateDraft();
                  setContent(event.target.value);
                }}
                spellCheck={false}
              />
            </label>
            {(fileError || run.error || contracts.error) && (
              <p className="ws-error" role="alert">
                {fileError || run.error?.message || contracts.error?.message}
              </p>
            )}
            <button
              className="ws-button primary"
              disabled={!content || run.isPending}
              onClick={() => {
                snapshot.reset();
                run.mutate();
              }}
            >
              <Icon name="play" size={16} />
              {run.isPending ? "Working…" : "Import events"}
            </button>
            {run.data && (
              <p role="status">
                {String(run.data.inserted)} events inserted ·{" "}
                {String(run.data.duplicates)} duplicates retained once.
              </p>
            )}
          </Card>
          <Card
            question="Build a historical snapshot"
            sub="Only facts known by the cutoff participate. Export the snapshot so your agent can map entities into a scenario."
          >
            <label className="ws-field">
              Site ID
              <input
                value={site}
                maxLength={256}
                placeholder="Leave blank for unscoped events"
                onChange={(event) => {
                  snapshot.reset();
                  setSite(event.target.value);
                  setProfile("");
                }}
              />
            </label>
            <label className="ws-field">
              Known at · ISO timestamp
              <input
                value={knownAt}
                placeholder="Leave blank for the current UTC time"
                onChange={(event) => {
                  snapshot.reset();
                  setKnownAt(event.target.value);
                }}
              />
            </label>
            {profiles.length > 0 && (
              <label className="ws-field">
                Decision profile
                <select
                  value={profile}
                  onChange={(event) => {
                    snapshot.reset();
                    setProfile(event.target.value);
                  }}
                >
                  <option value="">Custom assessment</option>
                  {profiles.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.id} · {item.revision}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {!profile && (
              <>
                <p>
                  Enter a source ID and its maximum age to assess freshness.
                </p>
                <label className="ws-field">
                  Source ID
                  <input
                    value={source}
                    onChange={(event) => {
                      snapshot.reset();
                      setSource(event.target.value);
                    }}
                  />
                </label>
                <label className="ws-field">
                  Maximum age in hours
                  <input
                    type="number"
                    min="0"
                    step="any"
                    value={maxAge}
                    onChange={(event) => {
                      snapshot.reset();
                      setMaxAge(event.target.value);
                    }}
                  />
                </label>
              </>
            )}
            {invalidRule && (
              <p role="alert">
                Enter a source ID and a maximum age of zero or more hours.
              </p>
            )}
            <button
              className="ws-button"
              disabled={snapshot.isPending || run.isPending || invalidRule}
              onClick={() => snapshot.mutate()}
            >
              Reconcile snapshot
            </button>
            {snapshot.data && (
              <p role="status">
                {snapshot.data.site_id && <>Site {snapshot.data.site_id} · </>}
                {snapshot.data.known_at} ·{" "}
                {snapshot.data.status === "historical"
                  ? "Historical snapshot. "
                  : ""}
                {freshness === "unconfigured"
                  ? "Freshness unchecked. Add a source and maximum age to assess readiness."
                  : freshness === "missing"
                    ? "Source data missing."
                    : freshness === "stale"
                      ? "Source data stale."
                      : "Source data fresh."}{" "}
                {freshness === "fresh" &&
                snapshot.data.ready &&
                snapshot.data.freshness.ready
                  ? "Ready."
                  : "Not ready."}
              </p>
            )}
            {snapshot.error && (
              <p role="alert" className="ws-error">
                {snapshot.error.message}
              </p>
            )}
          </Card>
        </div>
      </Section>
      <Section id="result" eyebrow="Result" question="What did we keep?">
        {retained.isLoading && <p role="status">Loading saved snapshot…</p>}
        {retained.error && <p role="alert">{retained.error.message}</p>}
        {!result && (
          <Card
            question="Keep the source attached."
            sub="Stable source IDs and revisions keep retries idempotent. Missing and stale facts stay visible instead of becoming confident guesses."
          />
        )}
        <div className="ws-stack">
          {result && (
            <Card question="Retained evidence">
              <div className="ws-actions">
                {snapshot.data?.snapshot_id && (
                  <WorkspaceLink
                    className="ws-button"
                    href={routeHref("data", {
                      snapshot: snapshot.data.snapshot_id,
                    })}
                  >
                    Open saved snapshot
                  </WorkspaceLink>
                )}
                <button
                  className="ws-button"
                  onClick={() =>
                    download(
                      "data-evidence.json",
                      JSON.stringify(result, null, 2),
                    )
                  }
                >
                  <Icon name="down" size={16} />
                  Export JSON
                </button>
              </div>
              {!!selectedSnapshot?.source_batches?.length && (
                <section aria-label="Source batches">
                  <h3>Source batches</h3>
                  {selectedSnapshot.source_batches.map((batch) => (
                    <SourceBatchReceipt
                      key={JSON.stringify([
                        batch.site_id,
                        batch.source,
                        batch.batch_id,
                      ])}
                      batch={batch}
                    />
                  ))}
                </section>
              )}
              <pre className="ws-source">{JSON.stringify(result, null, 2)}</pre>
            </Card>
          )}
        </div>
      </Section>
      <DemandForecast
        key={serviceSession()}
        example={contracts.data?.demand_forecast_example}
      />
      <ForecastCalibration
        example={contracts.data?.forecast_calibration_example}
      />
    </ResultPage>
  );
}

function SourceBatchReceipt({ batch }: { batch: SourceBatchReference }) {
  const [open, setOpen] = useState(false);
  const receipt = useQuery({
    queryKey: [
      "operational-source-batch",
      serviceSession(),
      batch.site_id,
      batch.source,
      batch.batch_id,
      batch.mapping_revision,
    ],
    queryFn: () => workspaceApi.sourceBatch(batch),
    enabled: open,
    retry: false,
  });
  return (
    <details
      className="ws-source-receipt"
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        {batch.site_id} · {batch.source} · {batch.batch_id}
      </summary>
      <p>
        Mapping {batch.mapping_revision} · {batch.event_identities.length}{" "}
        active {batch.event_identities.length === 1 ? "event" : "events"}
      </p>
      {receipt.isLoading && <p role="status">Loading batch receipt…</p>}
      {receipt.error && <p role="alert">{receipt.error.message}</p>}
      {receipt.isSuccess && (
        <dl>
          <dt>Import counts</dt>
          <dd>
            {receipt.data.inserted} added · {receipt.data.duplicates} already
            recorded
          </dd>
          <dt>Cursor</dt>
          <dd>
            {receipt.data.batch.expected_cursor ?? "Start"} →{" "}
            {receipt.data.batch.next_cursor}
          </dd>
          <dt>Fingerprint</dt>
          <dd>
            <code>{receipt.data.digest}</code>
          </dd>
        </dl>
      )}
    </details>
  );
}
