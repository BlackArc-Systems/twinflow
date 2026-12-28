import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ApiError, download } from "./api";
import { erpPortfolio } from "./clients/erpPortfolio";
import { serviceSession } from "./clients/transport";
import { navigate, routeHref } from "./routes";
import { RushAssessment } from "./RushAssessment";
import { WorkspaceLink } from "./WorkspaceLink";

export function ErpBaseline({ file, digest }: { file: File; digest: string }) {
  const [key] = useState(() => crypto.randomUUID());
  const create = useMutation({
    mutationFn: () => erpPortfolio.baseline(file, digest, key),
  });
  return (
    <div>
      <p>
        Store the validated snapshot and build a provisional plan using the
        active profile. Baseline solver · seed 17 · 2 second budget. No ERP
        changes.
      </p>
      {create.data ? (
        <WorkspaceLink
          className="ws-link"
          href={routeHref("integrations", {
            portfolio: create.data.portfolio_id,
          })}
        >
          Inspect portfolio {create.data.portfolio_id}
        </WorkspaceLink>
      ) : (
        <button
          className="ws-button"
          disabled={create.isPending}
          onClick={() => create.mutate()}
        >
          {create.isPending ? "Building baseline…" : "Build ERP baseline"}
        </button>
      )}
      {create.error && <p role="alert">{create.error.message}</p>}
    </div>
  );
}

export function ErpPortfolio({ portfolio = "" }: { portfolio?: string }) {
  const [draft, setDraft] = useState(portfolio);
  const [open, setOpen] = useState(!!portfolio);
  const session = serviceSession();
  const source = useQuery({
    queryKey: ["portfolio-evidence", session, portfolio],
    queryFn: () => erpPortfolio.evidence(portfolio),
    enabled: !!portfolio && open,
    gcTime: 0,
    retry: false,
  });
  const [key] = useState(() => crypto.randomUUID());
  const replay = useMutation({
    mutationFn: () => erpPortfolio.replay(source.data!, key),
  });
  const record = open && source.isSuccess ? source.data : null;
  return (
    <section
      className="ws-card ws-erp-evidence"
      aria-label="ERP portfolio evidence"
    >
      <h2>ERP portfolio evidence</h2>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!draft.trim()) return;
          if (draft.trim() === portfolio) {
            setOpen(true);
            void source.refetch();
          } else navigate("integrations", { portfolio: draft.trim() });
        }}
      >
        <label className="ws-field">
          Saved portfolio ID
          <input
            value={draft}
            maxLength={200}
            onChange={(e) => {
              setDraft(e.target.value);
              setOpen(false);
              replay.reset();
            }}
            required
          />
        </label>
        <button
          className="ws-button"
          disabled={!draft.trim() || source.isFetching}
        >
          Open evidence
        </button>
      </form>
      {open && source.isFetching && (
        <p role="status">Checking recorded inputs…</p>
      )}
      {open && source.error && <p role="alert">{source.error.message}</p>}
      {record && (
        <>
          <h3>Portfolio {record.portfolio_id}</h3>
          <p>
            {record.validity} · {record.source.system} /{" "}
            {record.source.instance} · As of {record.as_of} ·{" "}
            {record.plant_timezone}
          </p>
          <p>
            Extractor {record.source.extractor}{" "}
            {record.source.extractor_version}
            {record.source.generation &&
              " · generation " + record.source.generation}
          </p>
          <p>
            Problem {record.problem_id} ·{" "}
            {record.pipelines?.join(", ") || "Profile defaults"} · Seed{" "}
            {record.seed} · {record.budget_seconds} s
          </p>
          {record.replay_of && (
            <WorkspaceLink
              className="ws-link"
              href={routeHref("integrations", { portfolio: record.replay_of })}
            >
              Original portfolio {record.replay_of}
            </WorkspaceLink>
          )}
          <dl className="ws-contract-facts">
            <dt>Snapshot · {record.snapshot_schema}</dt>
            <dd>{record.snapshot_digest}</dd>
            <dt>Problem</dt>
            <dd>{record.problem_digest}</dd>
            <dt>Profile · {record.profile_signed ? "signed" : "unsigned"}</dt>
            <dd>{record.profile_digest}</dd>
            <dt>Calendar</dt>
            <dd>{record.calendars_digest}</dd>
            <dt>Engine</dt>
            <dd>
              TwinFlow {record.twinflow_version} · Builder{" "}
              {record.builder_version}
              {record.ortools_version &&
                " · OR-Tools " + record.ortools_version}
            </dd>
            <dt>Outcome</dt>
            <dd>{record.outcome_digest}</dd>
          </dl>
          <div
            className="ws-issues-table"
            role="region"
            aria-label="Recorded candidates"
            tabIndex={0}
          >
            <table aria-label="Candidate evidence">
              <thead>
                <tr>
                  <th>Candidate</th>
                  <th>Plan</th>
                  <th>Verification</th>
                  <th>Digest</th>
                </tr>
              </thead>
              <tbody>
                {record.candidates.map((row) => (
                  <tr key={row.plan_id}>
                    <th scope="row">{row.candidate_id}</th>
                    <td>{row.plan_id}</td>
                    <td>{row.verified === true ? "Verified" : "Unverified"}</td>
                    <td>{row.digest}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!record.candidates.length && <p>No candidates were recorded.</p>}
          <RushAssessment
            key={JSON.stringify([
              session,
              record.portfolio_id,
              record.outcome_digest,
            ])}
            source={record}
            checking={source.isFetching}
          />
          <p>
            Replay stores a new portfolio only when the recorded inputs and
            outcome match. No ERP records are changed.
          </p>
          <div className="ws-actions">
            <button
              className="ws-button"
              disabled={replay.isPending || !!replay.data || source.isFetching}
              onClick={() => replay.mutate()}
            >
              {replay.isPending ? "Replaying…" : "Replay recorded portfolio"}
            </button>
            <button
              className="ws-button"
              onClick={() =>
                download(
                  "portfolio-evidence.json",
                  JSON.stringify(record, null, 2),
                )
              }
            >
              Export portfolio evidence
            </button>
          </div>
          {replay.error && (
            <p role="alert">
              {replay.error instanceof ApiError &&
                replay.error.status === 409 &&
                "Replay conflict. "}
              {replay.error.message}
            </p>
          )}
          {replay.data && (
            <p role="status">
              Matching replay confirmed · {replay.data.candidates.length}{" "}
              candidates.{" "}
              <WorkspaceLink
                className="ws-link"
                href={routeHref("integrations", {
                  portfolio: replay.data.portfolio_id,
                })}
              >
                Inspect replay {replay.data.portfolio_id}
              </WorkspaceLink>
            </p>
          )}
        </>
      )}
    </section>
  );
}
