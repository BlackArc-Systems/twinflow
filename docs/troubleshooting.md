# Troubleshooting

![A machine with its side panel open, one gear marked, beside a magnifying lens and a wrench](images/headers/troubleshooting.webp)

Symptom, cause, fix. Use the workspace section for the current operator app, then the
legacy section for `model.yaml` and `plan.csv` command-line runs.

## The workspace API or front end won't connect

- Check that the API process is running on the address you expect. The local default is
  `http://127.0.0.1:8000`; the API terminal should show its startup message.
- If port 8000 is occupied, start the API on another free port and set
  `TWINFLOW_API_TARGET` in the `web` terminal to the same address before starting Vite.
  For example, use `http://127.0.0.1:8010` in both places.
- If the browser says the service is unavailable, check the service terminal for a
  startup or request error, then check the public probes and reload after the service is
  healthy:

  ```bash
  curl --fail-with-body http://127.0.0.1:8000/health
  curl --fail-with-body http://127.0.0.1:8000/ready
  ```

  `/health` reports process liveness. `/ready` returns HTTP 503 with `not_ready` when
  the workspace database cannot be read. Use **Help** in the workspace shell for input
  choices and screen-level recovery. The separate `/docs` link is the REST API reference.
- A sign-in message means the workspace has authentication enabled. Sign in through
  **Integrations** using the configured token; do not paste a service token into a URL
  or share it in a screenshot.

Keep the response's `X-Correlation-ID`, the service version from
`GET /api/workspace/runtime`, and the service log around the same UTC time when you
handoff a refusal. The runtime route needs authentication when the service is in token
mode. Do not attach the token or customer records.

See the [local start steps](install.md#local-development-from-a-checkout) and
[operator recovery guide](enterprise/README.md#operator-help-and-recovery).

## A scenario or process project won't import

- **The file is too large or unreadable.** Scenario import accepts a `.twin.yaml` or
  `.twin.json` capsule smaller than 5 MB. Re-save or export the file and try again.
- **The validator reports a field or path.** Correct the named field in the source file
  and import again. A capsule needs its schema version and domain-specific content; see
  [capsule examples](../examples/capsules/README.md).
- **A folder is missing process inputs.** Process projects belong in **Projects** and
  use the process project files, not a scenario capsule. Follow [Run a process in the
  workspace](how-to/run-a-process-in-the-workspace.md) for the file layout.
- **A bare `model.yaml` is rejected by scenario import.** It is a legacy floor model,
  not a capsule. Use it with the legacy CLI below or convert it with
  `twinflow scenario import`; see the [CLI guide](cli.md).

## Operational data or schedules are not ready

- **Events fail import.** Start from **Operational data → Load example** and confirm
  your file contains normalized JSON records or JSONL, under 5 MB. Read the issue and
  correct the record before trying again.
- **The snapshot is stale or incomplete.** Check its `known_at` cutoff, source age
  limit, source IDs, and reconciliation issues. Correct or re-import events, then build
  another snapshot. The `ready` state means its configured checks passed; it does not
  prove data completeness or prediction accuracy.
- **No verified schedule appears.** Read the schedule status and validation issues. A
  schedule is available only when the result is independently verified as feasible.
  Unsupported constraints and infeasibility do not provide an assignment to execute.
- **A run was cancelled or failed.** Open the job/run details and read its status and
  issue. Correct the input or limit and submit a new job; a cancelled job is not a
  completed result.

## Legacy floor-model and CLI problems

### The model won't validate

```bash
twinflow validate model.yaml
```

It prints one line per problem, as `path: message`. Common ones:

| Message mentions | Cause | Fix |
|---|---|---|
| unknown part / thing | a `routing`, `consumes`, or `emits` names a part not in `part_types` | add the part to `part_types`, or fix the typo |
| uom mismatch | a `consumes`/`emits`/`stock` uses a different unit than the part's declared `uom` | make the units match; a part has exactly one uom |
| branches must sum to 1.0 | a `quality_gate`'s branch probabilities don't total 1 | adjust the `prob` values |
| unknown supplier / supplier cycle | a stock's `supplier` names a missing stock, or two stocks supply each other | point `supplier` at a real upstream stock; break the cycle |
| routing step not a location | a `routing` step names something that isn't a declared location | fix the step name |

Validation inspects the raw config and never runs the sim, so it is fast and safe to run
often.

### The run never finishes (deadlock)

A run that hangs is almost always a material or routing dead end:

- **A stock starts empty with no way to refill.** A location consumes from a `material`
  stock that has no `reorder_point`/`refill_to` and no initial `initial`, so it waits
  forever. Fix: give the stock an `initial` level or a reorder policy.
- **A routing gap.** An operation's output has nowhere to go and the next step never gets
  its input. Fix: check `routing` lists the steps in the right order and every consumed
  `thing` is produced upstream (or supplied by a stock/plan release).
- **A WIP cap that is too low.** `release: {policy: wip_cap, wip_cap: N}` with a tiny `N`
  can stall if a single order needs more than `N` in flight. Fix: raise `wip_cap`.

Reproduce with `--reps 1` for the fastest signal, and read `twinflow validate` output
first.

### KPIs come back empty or zero

- **`on_time_pct` is 0 and every order shows no completion.** Nothing finished within the
  run horizon. The floor is too slow for the plan, or a step is starved. Look at
  `utilization_by_cell` and the wait breakdown (starved / blocked / material) to find the
  choke, then add capacity, staff, or material.
- **`inventory` is empty.** The model declares no `stocks`. That is expected; the inventory
  view only appears for floors with stocks.
- **`setup_hours` is 0.** No location declares `changeover_seconds`, or every job stays in
  one setup group. That is correct, not a bug.

### The optimizer seems stuck or slow

- **Budget vs space.** `budget` is the number of real (simulated) evaluations. A big grid
  with a small budget only explores a prefix; a stochastic optimizer on a tiny space just
  re-checks cached points until it stops. Every optimizer is guaranteed to terminate.
- **Reps drive the cost.** Each evaluation runs `reps` replications. Lower `reps` while
  exploring, then confirm the winner at higher `reps`.
- **Levers must be integers for `IntRange`.** `--lever` ranges are integer
  knobs (staffing, capacity, reorder points). A continuous knob is not yet a lever.

### Runs are slow or leave many folders

- Each replication runs in its own process (`multiprocessing`), and each writes a
  `runs/<id>/` folder. The CLI cleans up after itself; ad-hoc Python scripts do not.
- If you run the library directly in a loop, wrap it so the working directory is a scratch
  dir, or expect `runs/` to accumulate. They are safe to delete.
- On heavy machines, a killed test/optimize run can leave orphaned worker processes. Clear
  them with `pkill -9 -f "python -m pytest"` (or the matching command) before re-running.

### Multiprocessing errors ("can't pickle", "No module named __main__")

- Run scripts as real files with an `if __name__ == "__main__":` guard, not piped into
  `python -` from stdin. The worker processes re-import the main module by path, which a
  heredoc/stdin script does not have.

### Results aren't reproducible

They should be, exactly. If two runs differ:

- Confirm you pass the same `base_seed` (and, for a sweep/optimize, that the same lever
  values map to the same point).
- A new stochastic feature must draw from its own seeded RNG stream; if you added one and
  results drift, that stream is the suspect.
- The run stamp (`run_meta.json`) records the model hash, plan hash, seed, and dependency
  set. Two runs with the same stamp must produce the same numbers.

## Still stuck

- Re-read the relevant reference: [modeling.md](modeling.md) for config, [data.md](data.md)
  for the plan/event formats, [running.md](running.md) for how a run works.
- Reproduce with the smallest model and `--reps 1`, then share the `validate` output and the
  `run_meta.json` stamp.
