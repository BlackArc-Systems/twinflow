import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { workspaceApi, type Scenario } from "./api";
import { ScenarioView } from "./ScenarioView";
import { ExperimentView } from "./ExperimentView";
import { Icon } from "./Icons";
import { domainView } from "./domains";
import { navigate as go, type Route } from "./routes";

export function ScenarioLibrary({
  page,
  params,
  onImport,
  onBranch,
}: Route & { onImport: () => void; onBranch: (scenario: Scenario) => void }) {
  const cache = useQueryClient();
  const selectedId = params.scenario ?? "";
  const showScenarios = page === "library" || page === "experiments";
  const [search, setSearch] = useState("");
  const scenarios = useQuery({
    queryKey: ["scenarios"],
    queryFn: workspaceApi.scenarios,
    enabled: showScenarios,
  });
  const examples = useQuery({
    queryKey: ["examples"],
    queryFn: workspaceApi.examples,
    enabled: page === "library" && !selectedId,
  });
  const jobs = useQuery({
    queryKey: ["experiments"],
    queryFn: workspaceApi.jobs,
    enabled: page === "experiments" || (page === "library" && !!selectedId),
    refetchInterval: 2000,
  });
  const selected = scenarios.data?.find(
    (scenario) => scenario.id === selectedId,
  );
  function navigate(next: string, id = "") {
    go(next, id ? { scenario: id } : {});
  }
  function imported(scenario: Scenario) {
    void cache.invalidateQueries({ queryKey: ["scenarios"] });
    navigate("library", scenario.id);
  }
  const load = useMutation({
    mutationFn: workspaceApi.load,
    onSuccess: imported,
  });
  const run = useMutation({
    mutationFn: (reps: number) => workspaceApi.evaluate(selectedId, reps),
    onSuccess: (job) => {
      void cache.invalidateQueries({ queryKey: ["experiments"] });
      go("experiments", { id: job.id });
    },
  });
  const cancel = useMutation({
    mutationFn: workspaceApi.cancel,
    onSuccess: (_, id) => {
      void cache.invalidateQueries({ queryKey: ["experiment", id] });
      void cache.invalidateQueries({ queryKey: ["experiments"] });
    },
  });
  const error =
    (showScenarios && scenarios.error) ||
    (page === "library" && (examples.error || load.error || run.error)) ||
    (page === "experiments" && cancel.error) ||
    (showScenarios && jobs.error);
  const visible = (scenarios.data ?? []).filter((scenario) =>
    scenario.name.toLowerCase().includes(search.toLowerCase()),
  );
  return (
    <>
      {error && (
        <div className="ws-error" role="alert">
          {error.message}
          <button
            onClick={() => {
              void cache.invalidateQueries();
              load.reset();
              run.reset();
              cancel.reset();
            }}
          >
            Retry
          </button>
        </div>
      )}
      {page === "library" && selected && (
        <>
          <button className="ws-back" onClick={() => navigate("library")}>
            ← All scenarios
          </button>
          <ScenarioView
            scenario={selected}
            jobs={jobs.data ?? []}
            onRun={(reps) => run.mutate(reps)}
            onBranch={() => onBranch(selected)}
            busy={run.isPending}
          />
        </>
      )}
      {page === "library" && !selected && (
        <>
          <div className="ws-page-heading">
            <div>
              <span className="ws-eyebrow">YOUR OPERATIONS, EXPLORABLE</span>
              <h1>
                Understand today.
                <br />
                <span>Test what comes next.</span>
              </h1>
              <p>
                Load a scenario. Explore a process. Give your agents a place to
                test decisions.
              </p>
            </div>
            <button className="ws-button primary" onClick={() => onImport()}>
              <Icon name="plus" size={17} />
              Import a scenario
            </button>
          </div>
          <div className="ws-library-toolbar">
            <div>
              <h2>
                Scenario library{" "}
                <span className="ws-inline-count">
                  {scenarios.data?.length ?? 0}
                </span>
              </h2>
              <p>Versioned models of your operation, ready to explore.</p>
            </div>
            <input
              type="search"
              aria-label="Search scenarios"
              placeholder="Search scenarios…"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </div>
          {scenarios.isLoading ? (
            <div className="ws-skeleton-grid" aria-label="Loading scenarios">
              {[1, 2, 3].map((i) => (
                <div key={i} className="ws-skeleton" />
              ))}
            </div>
          ) : visible.length ? (
            <div className="ws-scenario-grid">
              {visible.map((scenario) => (
                <button
                  key={scenario.id}
                  className="ws-scenario-card"
                  onClick={() => navigate("library", scenario.id)}
                >
                  <div className="ws-scenario-art">
                    <div className="ws-mini-route">
                      {["box", "flow", "check"].map((icon, i) => (
                        <span key={icon}>
                          <Icon name={icon} size={20} />
                          {i < 2 && <i />}
                        </span>
                      ))}
                    </div>
                    <span className="ws-badge">
                      {scenario.parent_id ? "Alternative" : "Baseline"}
                    </span>
                  </div>
                  <div className="ws-scenario-body">
                    <h3>{scenario.name}</h3>
                    <p>
                      {scenario.summary.processes} processes <span>·</span>{" "}
                      {scenario.summary.orders} orders <span>·</span>{" "}
                      {scenario.summary.stocks} stocks
                    </p>
                    <footer>
                      <span>
                        Updated{" "}
                        {new Date(scenario.created_at).toLocaleDateString()}
                      </span>
                      <Icon name="arrow" size={18} />
                    </footer>
                  </div>
                </button>
              ))}
            </div>
          ) : (
            <div className="ws-first-scenario">
              <div className="ws-first-icon">
                <Icon name="layers" size={36} />
              </div>
              <div>
                <h2>
                  {search
                    ? "No scenarios match your search."
                    : "Your operation starts here."}
                </h2>
                <p>
                  {search
                    ? "Try another name or clear the search."
                    : "Bring a scenario file, or start with a working example below. Your original inputs stay intact as you explore alternatives."}
                </p>
              </div>
              {!search && (
                <button className="ws-button" onClick={() => onImport()}>
                  Choose a file
                  <Icon name="upload" size={16} />
                </button>
              )}
            </div>
          )}
          <section className="ws-starter-section">
            <div className="ws-section-heading">
              <div>
                <span className="ws-eyebrow">START WITH SOMETHING REAL</span>
                <h2>Explore a working example.</h2>
                <p>
                  Complete runnable models. Import one to inspect its
                  assumptions and test a baseline.
                </p>
              </div>
              <span className="ws-badge">Included examples</span>
            </div>
            <div className="ws-example-grid">
              {examples.data?.map((example, i) => (
                <button
                  className="ws-example"
                  key={example.id}
                  disabled={load.isPending}
                  onClick={() => load.mutate(example.id)}
                >
                  <span className={`ws-example-icon color-${i % 3}`}>
                    <Icon
                      name={domainView(example.domain).example.icon}
                      size={21}
                    />
                  </span>
                  <div>
                    <strong>{example.name}</strong>
                    <small>{domainView(example.domain).example.blurb}</small>
                  </div>
                  <Icon name="arrow" size={17} />
                </button>
              ))}
            </div>
          </section>
          <div className="ws-bottom-note">
            <Icon name="code" size={18} />
            <span>
              Agents use the same scenarios, experiments, and evidence as this
              workspace.
            </span>
            <button onClick={() => navigate("integrations")}>
              Explore agent access →
            </button>
          </div>
        </>
      )}
      {page === "experiments" && (
        <ExperimentView
          key={params.id}
          selectedId={params.id}
          jobs={jobs.data ?? []}
          scenarios={scenarios.data ?? []}
          onCancel={(id) => cancel.mutate(id)}
        />
      )}
    </>
  );
}
