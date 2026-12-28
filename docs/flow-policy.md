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
| `flow_control` | `release_rule` (`at_order`, `buffer_gate` or `rope`), `loading` (`forward` or `backward_then_forward`), and one buffer: `buffer_ratio` (up to 100) or `shipping_buffer_hours` (working hours, up to 8784), and `constraint_buffer_hours` in front of the drum, for the rope | `at_order`, `forward`, no buffer |
| `alerts` | `stock` (`low_cover_days`, `high_cover_days`, `long_check_days`, `touchy_spread`, `late_gain_share`, `more_stock_ratio`, `runs_short_share`, `end_stock_ratio`), `run_report` (`late_chance`, `risk_chance`, `choke_busy`, `next_busy`, `many_late_on_time`, `small_gain`), `forecast` (`late_chance`, `risk_chance`, `many_late_share`) | every limit unset; see "Report limits" |

- `policy_ref(policy)` gives `{id, version, digest}`. The digest is SHA-256 of the canonical JSON.
- `PRESETS`: `default` (today), `due_date_basic` (daily `edd`). `optimized_drum` is opt-in and about
  on-time delivery: goal weighted tardiness, daily `edd`, drum (`ortools`, `atcs->beam`), what-if
  `atcs->tabu`. The plant sets `constraints.drum_center`. The exact solver, `ortools`, does not run
  on shops with shift pauses yet. There it is refused, `atcs->beam` places the drum, and the answer
  names the drum solver used and shows the refusal. In a trial on 4 made-up shops a drum plan was
  not always better than plain `edd` (`tests/flow/drum_trial.py` repeats it).
- `protected_flow` releases work with `buffer_gate` and the default solvers. It has no buffer, so each
  site sets its own ratio or hours; without one the answers refuse by name (`buffer_ratio_missing`).
  The ratio decides the result: in the benchmark (`tests/flow/bench_job_shop.py`) ratio 1 gave 12% on
  time and ratio 8 gave 100% on the three tuning shops. Those numbers are only for the made-up shops.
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

## Buffers and the release gate

- The buffer of an order is time before its due date: the work time of its whole route times a ratio,
  or fixed hours. The order's own ratio (`buffer_ratios`) comes first, then `buffer_ratio`, then
  `shipping_buffer_hours`. There is no built-in ratio. The two settings together are refused.
- The release date is the latest start that still meets the due date, less the buffer.
- `flow_control.release_rule = "buffer_gate"`: `plan`, `react` and `what_if` start no `planned` order
  before its release date. They never hold a rush order, or an order with a running step, a step locked
  at a start or a step in the frozen window. An order without a ratio, without a due date, or due after
  the calendars end is planned without the gate, and a soft issue names it.
- `flow_control.release_rule = "rope"` ties release to `constraints.drum_center`, which it needs. The
  first plan has no gate and shows when each order is at the drum. The release date is that start, less
  the work in front of it, less the buffer. The second plan holds the orders until their dates. So a plan
  under the rope takes two solver budgets. Exceptions are those of the buffer gate.
- An order at the drum takes its own ratio, then `constraint_buffer_hours`, then the other buffer. It
  needs no due date. An order that does not visit the drum follows its due date, and takes
  `constraint_buffer_hours` only when the policy has no other buffer. An order on hold is not in the
  plan, so its date follows the due date too.
- `buffer_status` and `dispatch_list` show the shipping buffer, so they do not read
  `constraint_buffer_hours`.
- A gated plan leaves the standard queue time out, because the buffer already covers waiting.
- `at_order` asks for a buffer too, although its rule does not use one: a release answer without a
  buffer cannot show what is at risk.
- Known limit: with a vendor step beside the last plant step, the plan takes the vendor time off the due
  date of the whole order, and the release date does not. The two can disagree there.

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

The caller passes each record to its report. Nothing reads a policy by itself, and no command or
service passes one yet.

| Record | Pass it to | What follows it |
|---|---|---|
| `run_report` | `write_run_report(folder, records.run_report)`, `write_sweep_report(folder, records.run_report)` | late, at risk, choke point, next to choke, "many late", and which tested change ranks first (`small_gain`) |
| `stock` | `with_alerts(project, records.stock)` in `twinflow.extensions.analysis`, before `race` | the low stock line, the cautions, touchy rules, the longer check, and the low and high bands of the state map |
| `forecast` | `run_project(..., limits=records.forecast)` | the late list, the likely late and at risk counts, "many late" |

- Race the project that `with_alerts` returns. The state map is counted while the race runs, so a
  record passed only to `write_race_report(alerts=...)` changes the low stock line and the cautions
  but not the bands. `with_alerts` also puts the limits in the stored `scenario.json`.
- `high_cover_days` is read by the bands of the `family` view and by the inventory grid only.
- With no policy limit set, each report is the same as without a policy.
- Known limit: the race page has a fixed note that a rule is touchy when the gap is "more than a
  quarter" of its best profit. The touchy mark follows `touchy_spread`, but that note does not.

## Engine options that the policy sets

| Option | Home | Meaning |
|---|---|---|
| `Problem.max_family_campaign: int or None` | model, `kernel/dispatch.py` | After N operations in a row of one setup family on a machine, the next one is from another family when one could start there; otherwise the campaign goes on. |
| `honors_family_campaign` | seam, registry | A solver opts in. One that does not is refused by name when the limit is set, never run as if the limit were absent. The policy refuses it first, and also refuses a limit without `setups.family_param`. |
| `tie_break` param: `op_id`, `due`, `release`, `weight` | dispatch solvers | What decides between equal priorities. `op_id` is today and always the last resort. |
| `SchedulingProfile.expedite_class` | overrides | Tier an expedite override gives. 4 today. |
| `reschedule` params `max_degradation`, `warm_rule` | reactive | Today's constants become params with the same defaults. |
| `solve_with_drum(request, center_id, drum_pipelines, rest_pipelines, ...)` | `scheduling/drum.py` | Schedule the drum first, hold its machines and its order, then plan the rest. Verified on the original problem. |
| `plan_figures(problem, schedule, center)` | `scheduling/figures.py` | Late jobs, on-time share, overtime worked and hours at one center, to compare two plans. |
| `churn_percent(previous, schedule, tolerance)` | `scheduling/stability.py` | Share of still-open operations of the previous plan that moved. |
| `late_facts(...)`, `order_facts(...)` | `scheduling/explain.py` | Why a job is late, and why one operation ran before another, as facts with ids and seconds. `late_jobs` lists the late ones. |
| `late_causes(problem, facts, delays)` | `scheduling/explain.py` | The same waits by record: the job ahead, the machine, the purchase order, the vendor or the center. `delays` gives the parts of a release or a lag that the problem holds only as a sum. |
| `buffer_status(job, settings, at)` | `scheduling/flow_control/buffers.py` | Buffer size, share used, zone and threat level of one order. There is no built-in ratio. |
| `release_date(job, settings, at)` | `scheduling/flow_control/buffers.py` | The latest start of the path that rules, less the buffer. |
| `rope_date(job, slots, settings, at)`, `drum_slots(...)` | `scheduling/flow_control/rope.py` | The release date of an order from its planned drum steps. |
| `promise_date(...)`, `drum_lanes(...)`, `center_loads(...)` | `scheduling/flow_control/promise.py`, `relax.py` | The first gap at the drum for a new job, and the centers over 85 percent load. |
| `release_rows(...)`, `dispatch_rows(...)`, `worst_first(...)` | `scheduling/flow_control/` | Release, hold or blocked with one reason; the rank at a center; the orders by share of buffer used. |
| `flow_orders(...)`, `release_gate(...)`, `hold_until(...)` | `erp/flow_jobs.py`, `erp/release_gate.py` | Orders as buffer records, and the release dates written into a request. |
| `quote_route(...)`, `missing_material(...)` | `erp/quotes.py` | A standard routing and a quantity as a job, and the material that open orders leave uncovered. |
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
  solver was refused. The rest of the plan keeps the order at the drum, not its times, so the drum may
  wait for the next job in that order. When no plan can keep the order, the plan holds the starts
  instead, and the soft issue `drum_starts_held` says so.
- A second plan keeps every step in the frozen window. When a frozen or locked step cannot start at
  its time any more, the plan is refused with `no_feasible_slot`, and the message names the step.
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
- `release(snapshot, policy, horizon_days, buffer_ratios)`: the `planned` and `on_hold` orders in
  `release`, `hold` and `blocked`, each with one reason, and the missing item when material blocks it.
  Under the rope it makes the first plan of `plan`, so give it the same `previous_plan`, `overrides`,
  `k_table` and `seed`.
- `promise(snapshot, quantity, policy, item, routing, buffer_ratio, ...)`: the date for a new part. It
  plans the shop, takes the first gap at the drum, and adds half of the buffer after the last step. Every
  other center counts as free: `busy_centers` names those on the route over 85 percent load. Soft issues
  name material that is short or late (`material_short`, `material_late`) and steps that may not pause
  (`promise_can_be_early`). They do not change the date. A part
  without a bill of material gets a soft `material_not_checked`.
- `horizon_days` below 0 and `top_n` below 1 are refused by name.
- `buffer_status(snapshot, policy, orders, buffer_ratios)`: zone and share of buffer used of each order
  on the floor, worst first.
- `dispatch_list(snapshot, center, policy, top_n, buffer_ratios)`: what to run next at one center, the
  order most at risk first. Missing material is shown and never changes the rank.
- These three refuse an order without a ratio when the policy has no buffer (`buffer_ratio_missing`).
  Under `buffer_gate`, `release` needs none for a rush order.
- `buffer_ratios` maps an order to its own ratio. `plan`, `react` and `what_if` take it too. It is part
  of the `run_id` only when it is given.
- `what_if(snapshot, policy, scenarios)`: a scenario is a named alternate policy. The answer
  compares each one with the base plan.
- `rush_options(snapshot, rush, options, policy, constraint_center=...)`: up to three ways to take a
  rush order that is already in the snapshot: `OvertimeShift` (one more shift at a center),
  `PushOrders` (other orders start no earlier than a given time) and `Decline`. The base is the shop
  without the rush order. Each option gives its plan, the orders that turn late, and the difference in
  late jobs, on-time percent, overtime hours and constraint hours. Overtime is time worked, not the
  whole shift. `overtime_pay_hours` times an hourly wage is its cost. Nothing is saved.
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
