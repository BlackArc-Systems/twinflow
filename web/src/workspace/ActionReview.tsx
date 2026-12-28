import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AnswerHero } from "../decision/AnswerHero";
import { Card, Section, StatusPill } from "../decision/primitives";
import { download, workspaceApi, type ActionProposal } from "./api";
import { WorkspaceLink } from "./WorkspaceLink";
import { navigate, routeHref } from "./routes";
import { ResultPage } from "./ResultPage";

export function ActionReview({ job = "" }: { job?: string }) {
  const cache = useQueryClient();
  const proposals = useQuery({
    queryKey: ["proposals"],
    queryFn: workspaceApi.proposals,
  });
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: workspaceApi.jobs });

  const evidence = useQuery({
    queryKey: ["experiment", job],
    queryFn: () => workspaceApi.job(job),
    enabled: !!job,
    retry: false,
  });
  const record = evidence.data;
  const verified =
    !!job &&
    !evidence.isError &&
    record?.id === job &&
    record.status === "completed" &&
    !!record.scenario_id &&
    !!record.result &&
    record.domain !== "process";
  const candidates =
    jobs.data?.filter(
      (row) =>
        row.status === "completed" &&
        row.scenario_id &&
        row.domain !== "process",
    ) ?? [];
  const [kind, setKind] = useState("reschedule");
  const [reason, setReason] = useState("");
  const [effect, setEffect] = useState("");
  const [custom, setCustom] = useState(false);

  const [action, setAction] = useState(
    '{"type":"reschedule","reason":"Review experiment evidence"}',
  );
  const propose = useMutation({
    mutationFn: () =>
      workspaceApi.propose(
        job,
        custom
          ? JSON.parse(action)
          : {
              type: kind.trim(),
              reason: reason.trim(),
              expected_effect: effect.trim(),
            },
      ),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["proposals"] });
    },
  });
  const waiting = proposals.data?.length ?? 0;
  return (
    <ResultPage
      view="actions"
      title="Action review"
      project="Your workspace"
      scope="Dry runs only"
      sections={[
        { id: "decision", label: "Answer" },
        { id: "draft", label: "Draft" },
        { id: "proposals", label: "Proposals" },
      ]}
      hero={
        <AnswerHero
          eyebrow="FROM EVIDENCE TO A REVIEWABLE CHANGE"
          headline="Review the decision before acting."
          lede="Proposals retain their experiment and exact approved content. This workspace delivers dry runs only."
          figures={[
            {
              value: String(waiting),
              label:
                waiting === 1 ? "proposal on record" : "proposals on record",
            },
          ]}
        />
      }
    >
      <Section
        id="draft"
        eyebrow="Draft"
        question="What do you want to change?"
      >
        <Card
          question="Draft an action"
          sub="Your agent can also submit proposals through the published tool contract."
        >
          <label className="ws-field">
            Evidence experiment
            <select
              value={job}
              disabled={propose.isPending}
              onChange={(event) =>
                navigate("actions", { id: event.target.value })
              }
            >
              <option value="">Choose completed experiment</option>
              {job && !candidates.some((c) => c.id === job) && (
                <option value={job}>{job}</option>
              )}
              {candidates.map((row) => (
                <option key={row.id} value={row.id}>
                  {row.id} · {row.reps} replications
                </option>
              ))}
            </select>
          </label>
          {jobs.error && (
            <p role="alert">
              Experiment list unavailable. {jobs.error.message}
            </p>
          )}
          {job && evidence.isPending && <p role="status">Checking evidence…</p>}
          {job && !evidence.isPending && !verified && (
            <p role="alert">
              {evidence.error?.message ??
                "This record cannot support a proposal. Choose a completed scenario experiment."}
            </p>
          )}
          {verified && record && (
            <div className="ws-stack">
              <WorkspaceLink
                className="ws-link"
                href={routeHref("experiments", { id: job })}
              >
                Inspect experiment {job}
              </WorkspaceLink>
              <p>
                Scenario {record.scenario_id} · {record.reps} replications ·
                seed {record.seed}
              </p>
              {record.result?.interpretation && (
                <p>{record.result.interpretation}</p>
              )}
            </div>
          )}
          {jobs.data?.some(
            (row) => row.status === "completed" && !row.scenario_id,
          ) && <p>Process runs cannot be used for dry-run proposals yet.</p>}
          <fieldset disabled={propose.isPending} className="ws-proposal-fields">
            <legend>Proposed change</legend>
            <label>
              <input
                type="checkbox"
                checked={custom}
                onChange={(e) => setCustom(e.target.checked)}
              />{" "}
              Advanced JSON input
            </label>
            {custom ? (
              <label className="ws-field">
                Proposed action JSON
                <textarea
                  rows={7}
                  value={action}
                  onChange={(e) => setAction(e.target.value)}
                />
              </label>
            ) : (
              <>
                <label className="ws-field">
                  Action type
                  <input
                    value={kind}
                    onChange={(e) => setKind(e.target.value)}
                  />
                </label>
                <label className="ws-field">
                  What should change?
                  <textarea
                    rows={2}
                    value={effect}
                    onChange={(e) => setEffect(e.target.value)}
                    placeholder="Describe the proposed effect on the order or resource."
                  />
                </label>
                <label className="ws-field">
                  Reason for the change
                  <textarea
                    rows={2}
                    value={reason}
                    onChange={(e) => setReason(e.target.value)}
                    placeholder="Which result supports this change?"
                  />
                </label>
              </>
            )}
          </fieldset>
          <button
            className="ws-button primary"
            disabled={
              !verified ||
              propose.isPending ||
              (!custom && !(kind.trim() && effect.trim() && reason.trim()))
            }
            onClick={() => propose.mutate()}
          >
            Create proposal
          </button>
          {propose.data && (
            <p>Dry-run proposal {propose.data.id} saved for review.</p>
          )}
          {propose.error && (
            <p role="alert" className="ws-error">
              {propose.error.message}
            </p>
          )}
        </Card>
      </Section>
      <Section
        id="proposals"
        eyebrow="Proposals"
        question="What is waiting for review?"
      >
        <div className="ws-stack">
          {proposals.error && <p role="alert">{proposals.error.message}</p>}
          {proposals.data?.map((proposal) => (
            <ProposalCard key={proposal.id} proposal={proposal} />
          ))}
          {!waiting && !proposals.error && (
            <Card
              question="Nothing to review yet."
              sub="Create a proposal above and it shows up here."
            />
          )}
        </div>
      </Section>
    </ResultPage>
  );
}

function ProposalCard({ proposal }: { proposal: ActionProposal }) {
  const [reviewer, setReviewer] = useState("");
  const [revision, setRevision] = useState(
    proposal.proposal.expected_operational_revision,
  );
  const [key] = useState(() => crypto.randomUUID());
  const approval = useMutation({
    mutationFn: () =>
      workspaceApi.approve(proposal.id, proposal.proposal.digest, reviewer),
  });
  const delivery = useMutation({
    mutationFn: () =>
      workspaceApi.deliver(
        proposal.id,
        approval.data!.approval_id,
        revision,
        key,
      ),
  });
  const action = JSON.parse(proposal.proposal.action_json);
  const status = delivery.data?.entry?.status;
  return (
    <Card
      question={`Proposal ${proposal.id.slice(0, 8)}`}
      sub={`Evidence experiment ${proposal.proposal.result_id.slice(0, 8)}`}
    >
      <StatusPill kind="risk" label="Dry run only" />
      <p>
        <WorkspaceLink
          className="ws-link"
          href={routeHref("experiments", { id: proposal.proposal.result_id })}
        >
          Inspect experiment {proposal.proposal.result_id}
        </WorkspaceLink>
      </p>
      <p>
        Expected revision · {proposal.proposal.expected_operational_revision}
      </p>
      <dl>
        {Object.entries(action).map(([key, value]) => (
          <div key={key}>
            <dt>{key.replace(/_/g, " ")}</dt>
            <dd>{String(value)}</dd>
          </div>
        ))}
      </dl>
      <details>
        <summary>Exact action JSON</summary>
        <pre className="ws-source">{JSON.stringify(action, null, 2)}</pre>
      </details>
      <details>
        <summary>Exact proposal identity</summary>
        <code className="ws-source">{proposal.proposal.digest}</code>
      </details>
      {!approval.data ? (
        <>
          <label className="ws-field">
            Reviewer label
            <input
              value={reviewer}
              onChange={(event) => setReviewer(event.target.value)}
              placeholder="Name for the review record"
            />
          </label>
          <button
            className="ws-button"
            disabled={!reviewer.trim() || approval.isPending}
            onClick={() => approval.mutate()}
          >
            Approve this dry run
          </button>
        </>
      ) : (
        <>
          <p>
            Approved
            {approval.data.approved_by && " by " + approval.data.approved_by}
            {approval.data.expires_at
              ? " until " + approval.data.expires_at
              : " for 15 minutes"}
            . Only this exact proposal may be delivered.
          </p>
          <label className="ws-field">
            Current revision for dry-run check
            <input
              value={revision}
              disabled={delivery.isPending || !!delivery.data}
              onChange={(event) => setRevision(event.target.value)}
            />
          </label>
          <button
            className="ws-button primary"
            disabled={delivery.isPending || !!delivery.data}
            onClick={() => delivery.mutate()}
          >
            Deliver dry run
          </button>
        </>
      )}
      {(approval.error || delivery.error) && (
        <p role="alert" className="ws-error">
          {approval.error?.message || delivery.error?.message}
        </p>
      )}
      {delivery.data && (
        <>
          <p role="status">
            {status === "sent"
              ? "Dry run recorded."
              : status === "conflict"
                ? "Revision conflict. Review the current inputs before proposing another change."
                : "Dry run unconfirmed · " +
                  (status ?? "unknown status") +
                  "."}{" "}
            No operational system was changed.
          </p>
          <pre className="ws-source">
            {JSON.stringify(delivery.data, null, 2)}
          </pre>
          <button
            className="ws-button"
            onClick={() =>
              download(
                "dry-run-receipt.json",
                JSON.stringify(delivery.data, null, 2),
              )
            }
          >
            Export receipt
          </button>
        </>
      )}
    </Card>
  );
}
