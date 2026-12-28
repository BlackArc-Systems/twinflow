import { keys } from "../scope";
// New run: ask one question of one project (DESIGN.md workspace-process 4.2). Form state,
// submit and progress live here; the parts draw what they are given.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { EmptyState } from "../../decision/primitives";
import type { ForecastResults } from "../../process/forecast/types";
import type { Forecast } from "../../process/types";
import { WorkspaceLink } from "../WorkspaceLink";
import {
  ApiError,
  projectsApi,
  runsApi,
  type Project,
  type RunJob,
  type RunRequest,
  type WhatIf,
} from "../api";
import { navigate, routeHref } from "../routes";
import {
  aboutWords,
  blockedReason,
  initialForm,
  moveTicked,
  requestBody,
  runEntries,
  settingsLine,
  suggested,
  withRequest,
  type RunForm,
} from "./newRun";
import { NumberEditor } from "./NumberEditor";
import { draftName, editsToChanges, issuesByPath } from "./numbers";
import { RequestPicker } from "./RequestPicker";
import { RunProgress } from "./RunProgress";
import { RunSettings } from "./RunSettings";
import { RunSummary } from "./RunSummary";
import { StackSwitch } from "./StackSwitch";
import { StatePicker } from "./StatePicker";
import { WhatIfPicker } from "./WhatIfPicker";

// The engine stores scenarios. A published forecast instead includes the
// suggestions that can be selected from its cards.
type SourceForecast = Pick<ForecastResults, "request" | "inputs"> & {
  forecast: Forecast | ForecastResults["forecast"];
};

export function NewRunPage(props: {
  projectId: string | null;
  request?: "forecast";
  whatif?: string;
  source?: string;
}) {
  const rows = useQuery({ queryKey: keys.projects, queryFn: projectsApi.list });
  const openId =
    props.projectId ??
    rows.data?.find((r) => r.status === "imported")?.id ??
    rows.data?.[0]?.id ??
    null;
  const project = useQuery({
    queryKey: keys.project(openId),
    queryFn: () => projectsApi.get(openId!),
    enabled: !!openId,
  });
  const source = useQuery({
    queryKey: keys.run(props.source),
    queryFn: () => runsApi.get<SourceForecast>(props.source!),
    enabled: !!props.source,
    retry: false,
  });
  if (props.source && source.isPending)
    return <p role="status">Checking the original forecast…</p>;
  const original = source.data?.result?.inputs;
  // The engine identifies a state by date. The workspace keeps its own ID.
  const inputs =
    original?.state && source.data?.state_id
      ? { ...original, state: { ...original.state, id: source.data.state_id } }
      : original;
  const forecast = source.data?.result?.forecast;
  const change = project.data?.whatifs.find((item) => item.id === props.whatif);
  let issue = "";
  if ((props.source || props.whatif) && !props.projectId)
    issue = "The link does not identify the original project.";
  else if (
    props.source &&
    (source.isError ||
      source.data?.id !== props.source ||
      source.data?.project !== props.projectId ||
      source.data.result?.request !== "forecast" ||
      !props.whatif ||
      !forecast ||
      !inputs?.state?.id ||
      !inputs.config?.version ||
      !inputs.settings ||
      ("what_ifs" in forecast &&
        !forecast.what_ifs.some((item) => item.whatif === props.whatif)))
  )
    issue = "The original forecast and change could not be verified.";
  else if (project.data && props.whatif && !change)
    issue = "This change is no longer available in this project.";
  else if (
    project.data &&
    inputs &&
    inputs.config.version !== project.data.imported?.config_version
  )
    issue = "The setup has changed since this forecast.";
  else if (
    project.data &&
    inputs &&
    !project.data.states.some((s) => s.id === inputs.state?.id)
  )
    issue = "The original starting state is no longer available.";
  if (issue)
    return (
      <section>
        <h1>Check the forecast before running</h1>
        <p role="alert">{issue}</p>
        <WorkspaceLink
          className="ws-button"
          href={routeHref("new-run", { project: props.projectId ?? undefined })}
        >
          Start a new run with the current setup
        </WorkspaceLink>
      </section>
    );
  return (
    <section className="ws-page ws-tw" aria-label="New run">
      {(rows.error || project.error) && (
        <div className="ws-error" role="alert">
          {rows.error?.message || project.error?.message}
        </div>
      )}
      {rows.data && !rows.data.length && (
        <EmptyState
          title="No projects yet."
          body={
            <p>
              <a href={routeHref("projects")}>Add a project</a> first, then ask
              it a question.
            </p>
          }
        />
      )}
      {project.data && (
        <RunPanel
          key={JSON.stringify([
            project.data.id,
            props.request,
            props.whatif,
            props.source,
          ])}
          project={project.data}
          projects={rows.data ?? []}
          request={props.request}
          change={change}
          inputs={inputs}
          source={props.source}
        />
      )}
    </section>
  );
}

function RunPanel(props: {
  project: Project;
  projects: { id: string; label: string }[];
  request?: "forecast";
  change?: WhatIf;
  inputs?: ForecastResults["inputs"];
  source?: string;
}) {
  const { project } = props;
  const cache = useQueryClient();
  const [form, setForm] = useState<RunForm>(() => {
    let initial = initialForm(project);
    if (props.request || props.change)
      initial = withRequest(initial, "forecast", project);
    if (props.change) initial.ticked = [props.change.id];
    if (props.inputs?.state) {
      initial.state = props.inputs.state.id;
      initial.settings = props.inputs.settings;
    }
    return initial;
  });
  const [started, setStarted] = useState<RunJob[] | null>(null);
  // The number editor's unsaved edit: typed text by path, its name, ticked or not.
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [name, setName] = useState<string | null>(null);
  const [draftTicked, setDraftTicked] = useState(true);
  const [serverErrors, setServerErrors] = useState<Record<string, string>>({});
  // The order the changes are shown, and stacked, in.
  const [order, setOrder] = useState(() => project.whatifs.map((w) => w.id));
  const shown = [
    ...order.flatMap((id) => project.whatifs.filter((w) => w.id === id)),
    ...project.whatifs.filter((w) => !order.includes(w.id)),
  ];
  const conflicts = useQuery({
    queryKey: ["conflicts", project.id, form.ticked],
    queryFn: () => projectsApi.whatIfConflicts(project.id, form.ticked),
    enabled: form.stack && form.ticked.length > 1,
    retry: false,
  });
  const rows = project.key_numbers.flatMap((g) => g.rows);
  const changes = editsToChanges(rows, edits);
  const label = name ?? draftName(rows, edits);
  const draft = changes.length
    ? {
        label: label || "A change to try",
        count: changes.length,
        ticked: draftTicked,
      }
    : null;
  const DRAFT = "__draft__";
  const withDraft: RunForm = draft?.ticked
    ? { ...form, ticked: [...form.ticked, DRAFT] }
    : form;
  const labels: Record<string, string> = {
    ...Object.fromEntries(project.whatifs.map((w) => [w.id, w.label])),
    [DRAFT]: draft?.label ?? "",
  };
  const entries = runEntries(withDraft, labels);
  const blocked = blockedReason(withDraft, project);

  const failed = (error: Error) =>
    setServerErrors(
      error instanceof ApiError && error.issues.length
        ? issuesByPath(error.issues as { path?: string; words?: string }[])
        : { "": error.message },
    );
  const makeWhatIf = (save: boolean) =>
    projectsApi.createWhatIf(project.id, {
      label: draft!.label,
      changes,
      save,
    });
  const save = useMutation({
    mutationFn: () => makeWhatIf(true),
    onMutate: () => setServerErrors({}),
    onSuccess: (made: WhatIf) => {
      cache.setQueryData<Project>(["project", project.id], {
        ...project,
        whatifs: [...project.whatifs.filter((w) => w.id !== made.id), made],
      });
      void cache.invalidateQueries({ queryKey: ["project", project.id] });
      setOrder([
        ...shown.map((w) => w.id).filter((w) => w !== made.id),
        made.id,
      ]);
      setForm({ ...form, ticked: [...form.ticked, made.id] });
      setEdits({});
      setName(null);
      setDraftTicked(true);
    },
    onError: failed,
  });
  // A lost response can leave the jobs running. Reuse the exact body, including
  // the unsaved change ID, until the operator submits different inputs.
  const lastAttempt = useRef<{ inputs: string; body: RunRequest } | null>(null);
  const submit = useMutation({
    mutationFn: async () => {
      const inputs = JSON.stringify([
        project.id,
        project.imported?.config_version,
        form,
        draft?.ticked ? [draft.label, changes] : null,
      ]);
      if (lastAttempt.current?.inputs === inputs)
        return runsApi.submit(project.id, lastAttempt.current.body);
      // An unsaved edit still runs: it goes up unsaved and runs under its id.
      const ticked = draft?.ticked
        ? [...form.ticked, (await makeWhatIf(false)).id]
        : form.ticked;
      const body = requestBody({ ...form, ticked }, crypto.randomUUID());
      if (props.inputs) body.config_version = props.inputs.config.version;
      if (props.source) body.source_run_id = props.source;
      lastAttempt.current = { inputs, body };
      return runsApi.submit(project.id, body);
    },
    onMutate: () => setServerErrors({}),
    onSuccess: (group) => setStarted(group.jobs),
    onError: (error) => {
      if (error instanceof ApiError && error.issues.length) failed(error);
    },
  });

  const toggle = (id: string) => {
    const on = new Set(form.ticked);
    if (on.has(id)) on.delete(id);
    else on.add(id);
    setForm({
      ...form,
      ticked: shown.map((w) => w.id).filter((w) => on.has(w)),
    });
  };
  const move = (id: string, by: -1 | 1) => {
    const next = moveTicked(
      shown.map((w) => w.id),
      form.ticked,
      id,
      by,
    );
    setOrder(next);
    setForm({ ...form, ticked: next.filter((w) => form.ticked.includes(w)) });
  };

  return (
    <>
      <div className="ws-ph">
        <div>
          <span className="ws-eyebrow">NEW RUN · {project.label}</span>
          <h1>What do you want to know?</h1>
          <p>
            Pick a question, pick the numbers to start from, and pick the
            changes to try. Your setup is never edited.
          </p>
        </div>
        {props.projects.length > 1 && (
          <label className="ws-ctl">
            Project
            <select
              className="ws-in"
              value={project.id}
              onChange={(e) =>
                navigate("new-run", {
                  project: e.target.value,
                  request: props.request,
                })
              }
            >
              {props.projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {!project.imported && (
        <div className="ws-error" role="note">
          Import the project first.{" "}
          <a href={routeHref("projects", { id: project.id })}>
            Open it in Projects
          </a>
        </div>
      )}
      <div className="ws-rp">
        <div className="ws-rp-form">
          <RequestPicker
            value={form.request}
            unit={project.unit}
            units={project.units}
            canForecast={project.states.length > 0}
            onChange={(q) => setForm(withRequest(form, q, project))}
          />
          <StatePicker
            states={project.states}
            value={form.state}
            request={form.request}
            units={project.units}
            onChange={(state) => setForm({ ...form, state })}
          />
          <WhatIfPicker
            whatifs={shown}
            ticked={form.ticked}
            draft={draft}
            onToggle={toggle}
            onToggleDraft={() => setDraftTicked(!draftTicked)}
            mover={
              form.stack
                ? (id) =>
                    form.ticked.includes(id) && (
                      <>
                        <button
                          type="button"
                          className="ws-move"
                          aria-label={`Move ${labels[id]} up`}
                          onClick={(e) => {
                            e.preventDefault();
                            move(id, -1);
                          }}
                        >
                          ↑
                        </button>
                        <button
                          type="button"
                          className="ws-move"
                          aria-label={`Move ${labels[id]} down`}
                          onClick={(e) => {
                            e.preventDefault();
                            move(id, 1);
                          }}
                        >
                          ↓
                        </button>
                      </>
                    )
                : undefined
            }
          >
            <StackSwitch
              on={form.stack}
              count={withDraft.ticked.length}
              conflicts={conflicts.data?.conflicts ?? []}
              onChange={(stack) => setForm({ ...form, stack })}
            />
            <NumberEditor
              groups={project.key_numbers}
              edits={edits}
              serverErrors={serverErrors}
              name={label}
              canSave={changes.length > 0}
              saving={save.isPending}
              open={!project.whatifs.length}
              onEdit={(path, text) => {
                setEdits({ ...edits, [path]: text });
                const { [path]: _gone, ...rest } = serverErrors;
                setServerErrors(rest);
              }}
              onName={setName}
              onSave={() => save.mutate()}
            />
          </WhatIfPicker>
          <RunSettings
            value={form.settings}
            request={form.request}
            line={settingsLine(form)}
            suggestedDays={suggested(project).horizon_days}
            onChange={(settings) => setForm({ ...form, settings })}
          />
        </div>
        <aside className="ws-rp-side" aria-label="Your run">
          {started ? (
            <RunProgress started={started} />
          ) : (
            <RunSummary
              project={project}
              form={form}
              entries={entries}
              stackedCount={withDraft.stack ? withDraft.ticked.length : 0}
              about={aboutWords(form, project)}
              blocked={blocked}
              sending={submit.isPending}
              onRun={() => submit.mutate()}
            />
          )}
          {submit.error && (
            <div className="ws-error" role="alert">
              {submit.error.message}
              {(!(submit.error instanceof ApiError) ||
                submit.error.status >= 500) && (
                <p>
                  Check run history for accepted jobs. Retry here without
                  changing the inputs to reuse the same request.
                </p>
              )}
            </div>
          )}
        </aside>
      </div>
    </>
  );
}
