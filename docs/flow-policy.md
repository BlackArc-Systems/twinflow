# Flow policy layer

Status: accepted. Decided by the product owner. This page is the contract for `twinflow/flow/`.

## The rule

- `twinflow/flow/` decides **what and why**: settings, choices, and which piece runs when.
- The engine (`twinflow/scheduling`, `twinflow/erp`) works out **how**: sequencing rules, solvers,
  calendar math, the verifier, the simulator.
- `flow/` holds settings and orchestration only. If scheduling math shows up there, it moves to
  the engine and becomes an option that the policy sets.
- The default policy gives the same answers as before this layer existed.

## Import rules (enforced in tests/test_boundaries.py)

- `flow` may import the standard library, pydantic, the `twinflow.scheduling` facade,
  `twinflow.erp`, `twinflow.alerts` (the plain limit records) and
  `twinflow.application.portfolio_port`, the one adapter to the portfolio and the K table.
  Nothing else from `application`, and never an algorithm leaf, the kernel, numpy or ortools.
- `scheduling` and `erp` never import `flow`.
- `flow` never reads a clock. `as_of` is an input.

## The policy

`SchedulingPolicy` in `flow/policy.py`: frozen, unknown fields refused, bounded lists.
`schema_version = "twinflow.policy/1"`, `id`, `version` (int, 1 or more), then these sections.

| Section | Settings | Default (same as today) |
|---|---|---|
| `objective` | `goal` (an `ObjectiveSpec`), `load_weights`, `menu_axes`, `tier_weights` {1, 2, 4}, `customer_tiers` (customer class to tier), `default_tier`, `stock_tier`, `rush_tier`, `expedite_tier`, `material_order` (`due` or `class`: who gets scarce material first), `robustness_load_targets` | the `SchedulingProfile` and `ErpPolicy` defaults |
| `reschedule` | `on_machine_down`, `on_rush`, `on_scrap`, `on_late_outside`, `on_periodic` (each `replan`, `insert` for rush only, or `ignore`), `min_down_minutes`, `min_scrap_percent`, `min_outside_late_hours`, `every_hours`, `frozen_hours`, `frozen_tolerance_minutes`, `churn_weight`, `max_churn_percent`, `over_limit` (`flag` or `keep_previous`), `max_degradation`, `warm_rule`, `improver` | no frozen window, no limits |
| `solvers` | `daily`, `drum`, `what_if`, `reschedule` (each a tuple of pipelines), `budget_seconds` per job, `drum_share` (share of the budget for the drum step), `workers`, `params` by solver name, `tie_break`, `id_order` (`text` or `number`), `learning` (`off` or `table`) | `daily` and `what_if` = (`baseline`,), no drum |
| `constraints` | `overtime`, `alternate_machines`, `alternate_penalty_minutes`, `max_family_campaign`, `outside_vendor_swap` (`never` or `when_faster`), `drum_center`, `queue_time` | overtime, alternates and queue time on, no campaign limit, no swap |
| `setups` | `family_param` (the setup parameter that names a step's family), `functions` (work center to setup function) | none |
| `horizon` | `days`, `hard`, `due_at`, `shortage`, `po_grace_hours`, `shift_crossing`, `batch_shift_crossing`, `keep_past_release`, `look_back_days` (0 to 730), `whole_seconds` | the `ErpPolicy` defaults |
| `flow_control` | `loading` (`forward` or `backward_then_forward`) | `forward` |
| `alerts` | `stock` (`low_cover_days`, `high_cover_days`, `long_check_days`, `touchy_spread`, `late_gain_share`, `more_stock_ratio`, `runs_short_share`, `end_stock_ratio`), `run_report` (`late_chance`, `risk_chance`, `choke_busy`, `next_busy`, `many_late_on_time`, `small_gain`), `forecast` (`late_chance`, `risk_chance`, `many_late_share`) | every limit unset; see "Report limits" |

- `policy_ref(policy)` gives `{id, version, digest}`. The digest is SHA-256 of the canonical JSON.
- `PRESETS`: `default` (today), `due_date_basic` (daily `edd`). `optimized_drum` is opt-in and about
  on-time delivery: goal weighted tardiness, daily `edd`, drum (`ortools`, `atcs->beam`), what-if
  `atcs->tabu`. The plant sets `constraints.drum_center`. The exact solver, `ortools`, does not run
  on shops with shift pauses yet. There it is refused, `atcs->beam` places the drum, and the answer
  names the drum solver used and shows the refusal. In a trial on 4 made-up shops a drum plan was
  not always better than plain `edd` (`tests/flow/drum_trial.py` repeats it).
- `resolve(name_or_policy)` returns a policy or a named error.
- `to_profile(policy, job, *, revising)` in `flow/compile.py` copies settings into the engine's
  `PlanningProfile`. It copies and converts units. It computes nothing else.
- The digest of the default policy is frozen, because stored plans name it. A test pins it. A field
  added later stays out of the document while it holds its default, as `alerts` does.

## Backward plans, order numbers and time

- `flow_control.loading = "backward_then_forward"` plans each order as late as its due date allows.
  An order that would have to start in the past is planned forward from now, and the plan lists it in
  `moved_forward` with the start it needed (`needed_start`). That start is empty when the calendars do
  not reach that far back, so set `horizon.look_back_days`.
- A backward plan needs one rule in `solvers.daily` and one in `solvers.what_if` (`baseline` counts as
  `edd`), and no `solvers.tie_break`. Anything else is refused. The engine solver is `latest_finish`,
  and a policy cannot name it itself. Replans and rush inserts keep their own solvers.
- An order due after the calendars end is refused by name (`due_after_calendar`). The calendars run
  `4 x horizon.days`, 730 days at most, or `horizon.days` (366 at most) with `horizon.hard`. The message
  names the `horizon.days` that reaches the date, or says that the date is past the limit.
- `solvers.id_order = "number"` puts WO-9 before WO-10, but only as the last tie. It needs a daily
  solver that reads it, or a backward plan.
- `constraints.queue_time = false` leaves the standard queue time out, for a plan that works out the
  queue itself.
- `horizon.keep_past_release = true` lets `fifo` read the true release dates. Today every past date
  counts as now. An open order without a release date is then refused (`no_release_date`).
- `horizon.whole_seconds = true` rounds each duration up to a whole second.

## Report limits

`alert_records(policy, *, stock=None, forecast=None)` returns the limits in force as the full
records of `twinflow.alerts`, ready to pass to the reports.

- A limit that the policy sets wins, one field at a time. An unset `stock` limit comes from the
  project's record (`stock=`), or else from the engine. An unset `forecast` limit comes from the
  project (`forecast=`, read with `twinflow.process.forecast_limits`). An unset `run_report` limit
  comes from the engine, because no project file holds those.
- A policy that sets a `forecast` limit needs the project's numbers, or it is refused by name.
- The limits are checked after they are put together. A policy `late_chance` under the project's
  `risk_chance` is refused, and the message gives both numbers and where each came from.
- A caller must store the returned records with the report (`dataclasses.asdict`). `policy_ref`
  alone does not prove which numbers were in force, because unset limits come from elsewhere.
- `run_report.many_late_on_time`: "many late" when the share of orders on time is under this.
- `forecast.many_late_share`: "many late" when more than this share of the jobs is likely late.

## Engine options that the policy sets

| Option | Home | Meaning |
|---|---|---|
| `Problem.max_family_campaign: int or None` | model, `kernel/dispatch.py` | After N operations in a row of one setup family on a machine, the next one is from another family when one could start there; otherwise the campaign goes on. |
| `honors_family_campaign` | seam, registry | A solver opts in. One that does not is refused by name when the limit is set, never run as if the limit were absent. The policy refuses it first, and also refuses a limit without `setups.family_param`. |
| `tie_break` param: `op_id`, `due`, `release`, `weight` | dispatch solvers | What decides between equal priorities. `op_id` is today and always the last resort. |
| `SchedulingProfile.expedite_class` | overrides | Tier an expedite override gives. 4 today. |
| `reschedule` params `max_degradation`, `warm_rule` | reactive | Today's constants become params with the same defaults. |
| `solve_with_drum(request, center_id, drum_pipelines, rest_pipelines, ...)` | `scheduling/drum.py` | Schedule the drum first, hold its machines and earliest starts, then plan the rest. Verified on the original problem. |
| `churn_percent(previous, schedule, tolerance)` | `scheduling/stability.py` | Share of still-open operations of the previous plan that moved. |
| `late_facts(...)`, `order_facts(...)` | `scheduling/explain.py` | Why a job is late, and why one operation ran before another, as facts with ids and seconds. `late_jobs` lists the late ones. |
| `late_causes(problem, facts, delays)` | `scheduling/explain.py` | The same waits by record: the job ahead, the machine, the purchase order, the vendor or the center. `delays` gives the parts of a release or a lag that the problem holds only as a sum. |
| `buffer_status(job, settings, at)` | `scheduling/flow_control/buffers.py` | Buffer size, share used, zone and threat level of one order. There is no built-in ratio. |
| `readiness_report(steps, actuals, finished)` | `scheduling/flow_control/readiness.py` | Data checks, a grade A, B or C, and a suggested buffer ratio. |
| `latest_finish` with params `rule`, `id_order` | `scheduling/algorithms/latest_finish.py` | Plans each step as late as the due date allows, and moves an order forward when that is in the past. |
| `id_order` param: `text`, `number` | dispatch solvers | How the last tie reads ids. |
| `ErpPolicy.id_order`, `use_queue_time`, `keep_past_release`, `look_back_days`, `whole_seconds` | erp | See `docs/enterprise/ERP-SCHEMA.md`. |
| `center_queue(...)` | `erp/center_queue.py` | The waiting steps of one work center in rule order, and why the others cannot start. |
| `ErpPolicy.use_alternates: bool = True` | erp | False keeps each operation on its most preferred machines. |
| `ErpPolicy.vendor_swap` and `RoutingOperation.outside_alternates` | erp | `when_faster` takes the shortest lead among the listed vendors. |

Stored digests must not change for a default value: a new field is left out of a digest's canonical
form while it holds its default.

## Operations

All in `twinflow.flow`, each taking `policy` as a preset name or a full policy:

- `plan(snapshot, policy, ...)`
- `plan` and `what_if` plan the drum first when `constraints.drum_center` is set: `solvers.drum` for
  the drum, then `solvers.daily` or `solvers.what_if` for the rest. Replans and rush inserts do not
  use the drum step, because planning the drum again from zero would move more released work.
  `react` says so in its reason.
  `source.method` names the stages that placed the drum, such as `daily/drum:atcs->beam/edd`, or
  `daily/drum:atcs/edd` when the beam stage found nothing better. The issues show why another drum
  solver was refused.
- `plan`, `react` and `what_if` take `overrides`, a planner's own orders such as an expedite. They
  go to the engine unchanged. `react` uses them only when the events call for a new plan.
  A lock frees only its own step from the frozen window. Later frozen steps keep their place, so a
  lock to a much later start can leave no plan.
- `react(snapshot, previous_plan, events, policy, ...)`: `decide(events, policy)` picks the action
  and gives a reason; `react` carries it out. The snapshot already holds the new facts, a rush
  order included. The answer names the steps that left the frozen window (`released_from_frozen`).
- A plan lists every outside step that went to a faster vendor (`vendor_swaps`), with the reason.
- `sequence(snapshot, center, rule, policy)`: the queue of one work center in the order of `rule`
  (`critical_ratio`, `edd`, `fifo` or `spt`), and in `not_ready` each step that cannot start with the
  reason. It uses the rule given here, not the solvers of the policy. Ties go by order number, read as
  a number. Queue time never hides a step.
- `what_if(snapshot, policy, scenarios)`: a scenario is a named alternate policy. The answer
  compares each one with the base plan.
- `explain_late(answer, order, policy)` and `why_this_order(answer, first, second, policy)`. They
  refuse a policy other than the plan's own, and need `answer.evidence`. The JSON leaves the
  evidence out, so a caller that stores plans stores it too and puts it back before asking.
  `explain_late` also gives `days_late` and `chain`: rows of cause, record, hours and text, from
  the last step back.

Every plan, comparison and explanation carries `source`: `engine`, `version`, `run_id`, `method`,
`as_of`, and `policy` = `{id, version, digest}`. `react` returns it on its `plan`. Numbers leave as
decimal strings.

## What stays in the engine

Numeric tolerances, size and safety limits, schema versions, and search tuning (tabu length, beam
width, cooling). Search tuning is reachable through `solvers.params` and is not a business setting.
