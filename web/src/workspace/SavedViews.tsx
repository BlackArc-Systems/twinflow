import { useState } from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { filters, operationViews, type Queue } from "./clients/operationViews";
import { serviceSession } from "./clients/transport";
import { routeHref } from "./routes";
import { WorkspaceLink } from "./WorkspaceLink";

type Props = {
  project?: string;
  queue: Queue;
  projects: { id: string; label: string }[];
};

export function SavedViews(props: Props) {
  const [open, setOpen] = useState(false);
  const session = serviceSession();
  return (
    <>
      <button
        className="ws-button small"
        aria-expanded={open}
        aria-controls="saved-views"
        onClick={() => setOpen(!open)}
      >
        Saved views
      </button>
      <section
        id="saved-views"
        className="ws-saved-views"
        hidden={!open}
        aria-label="Your saved views"
      >
        {open && (
          <ViewList
            key={JSON.stringify([session, props.project, props.queue])}
            {...props}
            session={session}
          />
        )}
      </section>
    </>
  );
}

function ViewList({
  session,
  project,
  queue,
  projects,
}: Props & { session: number }) {
  const cache = useQueryClient();
  const [name, setName] = useState("");
  const [confirm, setConfirm] = useState("");
  const scope = ["operation-views", session];
  const refresh = () => cache.invalidateQueries({ queryKey: scope });
  const views = useInfiniteQuery({
    queryKey: [...scope, project],
    queryFn: ({ pageParam }) => operationViews.list(project, pageParam),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => last.before ?? undefined,
    gcTime: 0,
    retry: false,
  });
  const save = useMutation({
    mutationFn: operationViews.save,
    onSuccess: () => {
      setName("");
      return refresh();
    },
  });
  const remove = useMutation({
    mutationFn: operationViews.remove,
    onSuccess: () => {
      setConfirm("");
      return refresh();
    },
  });
  const current = projects.find((p) => p.id === project);
  const rows = views.data?.pages.flatMap((p) => p.rows) ?? [];
  const busy = save.isPending || remove.isPending;
  return (
    <>
      <p>
        Save the project and queue filter for this workspace account. Opening
        the view checks the latest data.
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy && name.trim() && (!project || current))
            save.mutate({ name: name.trim(), project, queue });
        }}
      >
        <label>
          View name
          <input
            maxLength={80}
            value={name}
            disabled={busy}
            onChange={(e) => {
              save.reset();
              setName(e.target.value);
            }}
            required
          />
        </label>
        <button
          className="ws-button small"
          disabled={!name.trim() || busy || (!!project && !current)}
        >
          Save view
        </button>
      </form>
      {views.isError ? (
        <p role="alert">
          {views.error.message}{" "}
          <button className="ws-linkbtn" onClick={() => void views.refetch()}>
            Retry saved views
          </button>
        </p>
      ) : views.isPending ? (
        <p role="status">Loading saved views…</p>
      ) : !rows.length ? (
        <p>No views saved in this scope.</p>
      ) : (
        <ul className="ws-activity-list">
          {rows.map((row) => {
            const match = projects.find((p) => p.id === row.project);
            const valid =
              (!row.project || !!match) &&
              (!project || project === row.project);
            const label = filters.find(([key]) => key === row.queue)?.[1];
            return (
              <li key={row.id}>
                <div>
                  {valid && label ? (
                    <WorkspaceLink
                      className="ws-link"
                      href={routeHref("overview", {
                        project: row.project ?? undefined,
                        queue: row.queue === "all" ? undefined : row.queue,
                      })}
                    >
                      Open {row.name}
                    </WorkspaceLink>
                  ) : (
                    <span>{row.name} · unavailable</span>
                  )}
                  <small>
                    {row.project
                      ? (match?.label ?? row.project)
                      : "All projects"}{" "}
                    · {label}
                  </small>
                </div>
                {confirm === row.id ? (
                  <div>
                    <button
                      disabled={busy}
                      className="ws-button small"
                      onClick={() => remove.mutate(row.id)}
                    >
                      Confirm removal
                    </button>
                    <button
                      disabled={busy}
                      className="ws-linkbtn"
                      onClick={() => setConfirm("")}
                    >
                      Cancel
                    </button>
                  </div>
                ) : (
                  <button
                    disabled={busy}
                    className="ws-linkbtn"
                    aria-label={"Remove " + row.name}
                    onClick={() => {
                      remove.reset();
                      setConfirm(row.id);
                    }}
                  >
                    Remove
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {views.hasNextPage && (
        <button
          className="ws-linkbtn"
          disabled={views.isFetchingNextPage}
          onClick={() => void views.fetchNextPage()}
        >
          More saved views
        </button>
      )}
      {(save.error || remove.error) && (
        <p role="alert">{save.error?.message ?? remove.error?.message}</p>
      )}
    </>
  );
}
