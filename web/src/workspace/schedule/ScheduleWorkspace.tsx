import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { AnswerHero } from "../../decision/AnswerHero";
import { Section, Card, StatusPill } from "../../decision/primitives";
import { ResultPage } from "../ResultPage";
import { workspaceApi, download } from "../api";
import { assignmentCsv, readProblem, type ScheduleResult } from "./model";
import { OperationEditor } from "./OperationEditor";
import "./schedule.css";

function parseDraft(content: string): Record<string, unknown> {
  try {
    return JSON.parse(content);
  } catch {
    throw new Error("Enter valid JSON in Advanced or load the example.");
  }
}

export function ScheduleWorkspace() {
  const [content, setContent] = useState("");
  const [backend, setBackend] = useState("baseline");
  const [error, setError] = useState("");
  const [undo, setUndo] = useState<string[]>([]);
  const read = useRef(0);
  const contracts = useQuery({
    queryKey: ["tool-contracts"],
    queryFn: workspaceApi.contracts,
  });
  const doc = useMemo(() => readProblem(content), [content]);
  const solve = useMutation({
    mutationFn: () => workspaceApi.schedule(parseDraft(content), backend),
  });
  const preflight = useMutation({
    mutationFn: () =>
      workspaceApi.schedulePreflight(parseDraft(content), backend),
  });
  function invalidate() {
    read.current++;
    solve.reset();
    preflight.reset();
    setError("");
  }
  function replace(text: string) {
    invalidate();
    setContent(text);
    setUndo([]);
  }
  function edit(text: string) {
    invalidate();
    setUndo((previous) => [...previous.slice(-9), content]);
    setContent(text);
  }
  const record = solve.data;
  const result = record?.result as ScheduleResult | undefined;
  const schedule = result?.schedule;
  const assignments = schedule?.assignments ?? [];
  const horizon = assignments.reduce((max, a) => Math.max(max, a.end), 1);
  const id = typeof record?.id === "string" ? record.id : "";
  const verified =
    !!id &&
    result?.verified === true &&
    !!schedule &&
    ["FEASIBLE", "OPTIMAL"].includes(schedule.status);
  const issues = [...(result?.issues ?? []), ...(schedule?.issues ?? [])];
  const title = verified
    ? "A verified schedule is ready."
    : schedule
      ? "No verified schedule yet."
      : "Find a schedule that fits.";
  return (
    <ResultPage
      view="schedule"
      title="Scheduling"
      project={doc?.problem.id ?? "Your workspace"}
      scope="Checked plans"
      sections={[
        { id: "decision", label: "Answer" },
        { id: "input", label: "Orders" },
        { id: "result", label: "Result" },
      ]}
      hero={
        <AnswerHero
          eyebrow="PLAN WORK ACROSS AVAILABLE RESOURCES"
          headline={title}
          lede="Change a release, due time or qualified machine. The solver checks each new plan independently. Times are deterministic and carry no probability estimate."
        />
      }
    >
      <Section
        id="input"
        eyebrow="Inputs"
        question="Which order needs attention?"
      >
        <Card question="Scheduling problem">
          <div className="ws-plan-tools">
            <button
              className="ws-button"
              disabled={!contracts.data?.scheduling_example}
              onClick={() =>
                replace(
                  JSON.stringify(contracts.data!.scheduling_example, null, 2),
                )
              }
            >
              Load example
            </button>
            <label className="ws-field">
              Import JSON
              <input
                type="file"
                accept=".json"
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  if (!file) return;
                  replace("");
                  const key = read.current;
                  if (file.size > 5242880) {
                    setError("Choose a file smaller than 5 MB.");
                    return;
                  }
                  try {
                    const text = await file.text();
                    if (key === read.current) replace(text);
                  } catch {
                    if (key === read.current)
                      setError("The file could not be read.");
                  }
                }}
              />
            </label>
            <button
              className="ws-button"
              disabled={!undo.length}
              onClick={() => {
                invalidate();
                setContent(undo[undo.length - 1]);
                setUndo(undo.slice(0, -1));
              }}
            >
              Undo edit
            </button>
          </div>
          {doc ? (
            <OperationEditor doc={doc} edit={edit} assignments={assignments} />
          ) : (
            <p>
              {content
                ? "The grid requires a version 2 scheduling problem. Check Advanced for the original input."
                : "Load the cut-and-assemble example or import a version 2 scheduling problem."}
            </p>
          )}
          <details className="ws-plan-advanced">
            <summary>Advanced · request JSON</summary>
            <label className="ws-field">
              Operations and resource windows
              <textarea
                className="ws-json-editor"
                rows={12}
                value={content}
                onChange={(e) => replace(e.target.value)}
                spellCheck={false}
              />
            </label>
          </details>
          <div className="ws-plan-tools">
            <label className="ws-field">
              Scheduling method
              <select
                value={backend}
                onChange={(e) => {
                  invalidate();
                  setBackend(e.target.value);
                }}
              >
                <option value="baseline">Earliest-feasible baseline</option>
                <option value="ortools">CP-SAT optimization</option>
              </select>
            </label>
            <button
              className="ws-button"
              disabled={
                !content.trim() || preflight.isPending || solve.isPending
              }
              onClick={() => preflight.mutate()}
            >
              {preflight.isPending
                ? "Checking requirements…"
                : "Check requirements"}
            </button>
            <button
              className="ws-button primary"
              disabled={
                !content.trim() ||
                solve.isPending ||
                preflight.isPending ||
                preflight.data?.requirements_met === false
              }
              onClick={() => solve.mutate()}
            >
              {solve.isPending ? "Working…" : "Find schedule"}
            </button>
            <span role="status">
              {solve.isPending
                ? "Checking feasibility…"
                : verified
                  ? "Plan verified"
                  : content
                    ? "Unverified draft"
                    : ""}
            </span>
          </div>
          {preflight.data && (
            <div role="status">
              <p>
                {preflight.data.requirements_met
                  ? "The solver supports the required features. Find a schedule to check feasibility."
                  : "Resolve these requirements before solving."}
              </p>
              {preflight.data.issues.length > 0 && (
                <ul>
                  {preflight.data.issues.map((issue, index) => (
                    <li key={`${issue.path}-${issue.code}-${index}`}>
                      {issue.message}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {(error || preflight.error || solve.error || contracts.error) && (
            <p role="alert" className="ws-error">
              {error ||
                preflight.error?.message ||
                solve.error?.message ||
                contracts.error?.message}
            </p>
          )}
        </Card>
      </Section>
      <Section id="result" eyebrow="Result" question="Does the plan hold up?">
        {!schedule && (
          <Card
            question="No plan checked yet."
            sub="Find a schedule to see assignments. Every edit clears the previous plan and its export."
          />
        )}
        {schedule && result && (
          <Card question="Schedule result">
            <StatusPill
              kind={verified ? "ok" : "risk"}
              label={
                schedule.status +
                " · " +
                (verified ? "Verified" : "No verified plan")
              }
            />
            {id && (
              <p>
                Schedule ID <code>{id}</code>
              </p>
            )}
            {schedule.status === "UNKNOWN" && (
              <p>
                The solver reached no conclusion. Check its issues or try
                another method.
              </p>
            )}
            {schedule.primary_value != null && (
              <p>
                Objective · {schedule.primary_value}
                {schedule.best_bound != null &&
                  " · Best bound " + schedule.best_bound}
              </p>
            )}
            {!!issues.length && (
              <ul>
                {issues.map((issue, i) => (
                  <li key={i}>
                    {issue.path} · {issue.message}
                  </li>
                ))}
              </ul>
            )}
            {!!result.held_job_ids?.length && (
              <p>Held orders · {result.held_job_ids.join(", ")}</p>
            )}
            {!!result.released_from_frozen?.length && (
              <p>
                Released from frozen zone ·{" "}
                {result.released_from_frozen.join(", ")}
              </p>
            )}
            {assignments.length > 0 && (
              <div
                className="ws-plan-scroll"
                tabIndex={0}
                role="region"
                aria-label="Machine timeline"
              >
                <table aria-label="Schedule assignments">
                  <thead>
                    <tr>
                      <th>Operation</th>
                      <th>Machine</th>
                      <th>Start (s)</th>
                      <th>Setup end (s)</th>
                      <th>End (s)</th>
                      <th>Timeline (s)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {assignments.map((a) => (
                      <tr key={a.operation_id}>
                        <th scope="row">{a.operation_id}</th>
                        <td>{a.machine_id}</td>
                        <td>{a.start}</td>
                        <td>{a.setup_end ?? "—"}</td>
                        <td>{a.end}</td>
                        <td>
                          <div aria-hidden className="ws-schedule-track">
                            <span
                              style={{
                                marginLeft: (100 * a.start) / horizon + "%",
                                width:
                                  (100 * (a.end - a.start)) / horizon + "%",
                              }}
                            />
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {verified && (
              <button
                className="ws-button"
                onClick={() =>
                  download(
                    "schedule.csv",
                    assignmentCsv(assignments, id),
                    "text/csv",
                  )
                }
              >
                Export schedule CSV
              </button>
            )}
          </Card>
        )}
        {record && (
          <Card question="Retained evidence">
            <button
              className="ws-button"
              onClick={() =>
                download(
                  "schedule-evidence.json",
                  JSON.stringify(record, null, 2),
                )
              }
            >
              Export JSON
            </button>
            <details className="ws-plan-advanced">
              <summary>Advanced · solver evidence</summary>
              <pre className="ws-source">{JSON.stringify(record, null, 2)}</pre>
            </details>
          </Card>
        )}
      </Section>
    </ResultPage>
  );
}
