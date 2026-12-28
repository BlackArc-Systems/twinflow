// One client, every process (DESIGN.md workspace-process 4.7, BUILD-PLAN W22). Opening
// the page only reads the portfolio; nothing runs. A refresh (out of date, not run, all)
// or one row's "Run again" submits runs, polls them until they are done, then reads the
// totals again.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import "../../process/process.css";
import { EmptyState } from "../../decision/primitives";
import type { WsPortfolio } from "../../process/portfolio/client";
import {
  ApiError,
  clientsApi,
  downloadArtifact,
  projectsApi,
  runsApi,
} from "../api";
import { isRunActive } from "../RunHeader";
import type { RefreshOnly } from "./ClientHeader";
import { ClientView } from "./ClientView";

const POLL_MS = 1500;

/** Starts one Improve run of a project with its suggested settings. */
async function runProject(project: string, fallbackRuns: number) {
  const suggested = await projectsApi
    .get(project)
    .then((p) => p.suggested)
    .catch(() => null);
  return runsApi.submit(project, {
    request: "improve",
    state: null,
    whatifs: [null],
    settings: {
      runs: suggested?.runs ?? fallbackRuns,
      seed: suggested?.seed ?? 7,
    },
    request_key: crypto.randomUUID(),
  });
}

export function ClientPage(props: { clientId: string }) {
  const cache = useQueryClient();
  const key = ["client-portfolio", props.clientId];
  const [jobIds, setJobIds] = useState<string[]>([]);
  const [note, setNote] = useState("");

  const portfolio = useQuery({
    queryKey: key,
    queryFn: () => clientsApi.portfolio(props.clientId) as Promise<WsPortfolio>,
    enabled: !!props.clientId,
    retry: (count, error) =>
      !(error instanceof ApiError && error.status === 404) && count < 2,
    // A refresh started elsewhere: read again until it is done.
    refetchInterval: (query) => {
      const r = query.state.data?.refresh;
      return r && r.done < r.of && !jobIds.length ? POLL_MS : false;
    },
  });

  const jobs = useQuery({
    queryKey: ["client-runs", props.clientId, jobIds],
    queryFn: () => Promise.all(jobIds.map((id) => runsApi.get(id))),
    enabled: jobIds.length > 0,
    refetchInterval: (query) =>
      query.state.data?.every((j) => !isRunActive(j.status)) ? false : POLL_MS,
  });
  const finished = jobs.data?.filter((j) => !isRunActive(j.status)).length;
  const allDone =
    jobIds.length > 0 &&
    jobs.data?.length === jobIds.length &&
    finished === jobIds.length;

  useEffect(() => {
    if (!allDone) return;
    setJobIds([]);
    void cache.invalidateQueries({ queryKey: ["client-portfolio"] });
    void cache.invalidateQueries({ queryKey: ["projects"] });
  }, [allDone, cache]);

  const track = (group: { jobs: { id: string }[] }) => {
    setNote("");
    setJobIds((ids) => [...ids, ...group.jobs.map((j) => j.id)]);
  };
  const failed = (error: Error) => setNote(error.message);

  const attempt = useRef<{
    client: string;
    only: RefreshOnly;
    key: string;
  } | null>(null);
  const refresh = useMutation({
    mutationFn: (only: RefreshOnly) => {
      if (
        attempt.current?.client !== props.clientId ||
        attempt.current.only !== only
      ) {
        attempt.current = {
          client: props.clientId,
          only,
          key: crypto.randomUUID(),
        };
      }
      return clientsApi.refresh(props.clientId, only, attempt.current.key);
    },
    onSuccess: (group) => {
      attempt.current = null;
      track(group);
      if (group.refused.length) {
        const reasons = group.refused.map(
          (row) => `${row.label || row.project} — ${row.detail}`,
        );
        setNote(
          `${group.jobs.length} accepted, ${group.refused.length} could not start. ${reasons.join(" ")}`,
        );
      }
    },
    onError: failed,
  });
  const runAgain = useMutation({
    mutationFn: (project: string) =>
      runProject(project, portfolio.data?.about.runs ?? 30),
    onSuccess: track,
    onError: failed,
  });

  const model = portfolio.data;
  const running =
    jobIds.length > 0
      ? { done: allDone ? jobIds.length : (finished ?? 0), of: jobIds.length }
      : refresh.isPending || runAgain.isPending
        ? { done: 0, of: 0 }
        : null;

  return (
    <section
      className="ws-page ws-client"
      aria-label="Client portfolio"
      data-client={props.clientId}
    >
      {portfolio.isError && (
        <div className="tf-root ws-tw">
          <EmptyState
            title="This client could not be opened."
            body={<p>{(portfolio.error as Error).message}</p>}
          />
        </div>
      )}
      {portfolio.isPending && props.clientId && (
        <p className="ws-tw ws-run-loading" role="status">
          Opening the client…
        </p>
      )}
      {model && (
        <ClientView
          clientId={props.clientId}
          model={model}
          running={running}
          note={note}
          onRefresh={(only) => refresh.mutate(only)}
          onRunAgain={(project) => runAgain.mutate(project)}
          onExport={() =>
            void downloadArtifact(
              clientsApi.exportUrl(props.clientId),
              `${props.clientId}-portfolio.html`,
              "text/html",
            ).then(() => setNote(""), failed)
          }
        />
      )}
    </section>
  );
}
