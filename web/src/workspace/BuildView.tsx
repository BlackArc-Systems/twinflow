import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { download, workspaceApi } from "./api";
import { Icon } from "./Icons";

export function BuildView() {
  const cache = useQueryClient();
  const [name, setName] = useState("");
  const [facts, setFacts] = useState<Record<string, string>>({});
  const drafts = useQuery({
    queryKey: ["drafts"],
    queryFn: workspaceApi.drafts,
  });
  const save = useMutation({
    mutationFn: () => workspaceApi.draft(name, facts),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["drafts"] });
    },
  });
  return (
    <>
      <div className="ws-page-heading">
        <div>
          <span className="ws-eyebrow">FROM INFORMATION TO A TWIN</span>
          <h1>Start with what you know.</h1>
          <p>
            Capture the facts and questions an agent needs to build your
            scenario.
          </p>
        </div>
      </div>
      <div className="ws-two-column">
        <form
          className="ws-card"
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate();
          }}
        >
          <h2>Describe the operation</h2>
          <p>
            Leave uncertain details blank. Unknown facts remain questions for
            your agent.
          </p>
          <label className="ws-field">
            Operation name
            <input
              required
              maxLength={160}
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="e.g. Purchase approval process"
            />
          </label>
          {[
            {
              id: "process",
              title: "What flows, and in what order?",
              placeholder:
                "Parts, cases, requests… describe the steps and handoffs.",
            },
            {
              id: "resources",
              title: "What limits the work?",
              placeholder: "People, skills, machines, suppliers, shared tools…",
            },
            {
              id: "demand",
              title: "What work needs to be done?",
              placeholder: "Orders, quantities, release dates, commitments…",
            },
            {
              id: "durations",
              title: "How long does the work take?",
              placeholder: "Measured times, estimates, and what varies…",
            },
            {
              id: "constraints",
              title: "What can block progress?",
              placeholder:
                "Calendars, materials, approvals, documents, quality rules…",
            },
          ].map((field) => (
            <label className="ws-field" key={field.id}>
              {field.title}
              <textarea
                rows={2}
                placeholder={field.placeholder}
                value={facts[field.id] ?? ""}
                onChange={(event) =>
                  setFacts({ ...facts, [field.id]: event.target.value })
                }
              />
            </label>
          ))}
          {save.error && <p className="ws-error">{save.error.message}</p>}
          <button className="ws-button primary" disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save building brief"}
            <Icon name="arrow" size={16} />
          </button>
        </form>
        <aside className="ws-stack">
          <section className="ws-card ws-assumptions">
            <Icon name="spark" />
            <h2>A brief for your agent.</h2>
            <p>
              This saves your facts and identifies unanswered questions. Your
              agent translates the brief and source records into a validated
              scenario using the published schema.
            </p>
            <p>
              Saving a brief does not create a runnable twin or invent missing
              details.
            </p>
          </section>
          {drafts.data?.map((draft) => (
            <section className="ws-card" key={draft.id}>
              <div className="ws-card-heading">
                <h3>{draft.name}</h3>
                <span className="ws-badge">Draft</span>
              </div>
              <p>{draft.questions.length} questions still open</p>
              <ul className="ws-question-list">
                {draft.questions.map((question) => (
                  <li key={question.id}>{question.question}</li>
                ))}
              </ul>
              <button
                className="ws-button"
                onClick={() =>
                  download(
                    `${draft.name}-brief.json`,
                    JSON.stringify(draft, null, 2),
                  )
                }
              >
                <Icon name="down" size={16} />
                Export agent brief
              </button>
            </section>
          ))}
        </aside>
      </div>
    </>
  );
}
