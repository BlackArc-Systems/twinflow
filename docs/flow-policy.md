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
  `twinflow.erp` and `twinflow.execution.policy`. Never an algorithm leaf, the kernel, numpy or ortools.
- `scheduling` and `erp` never import `flow`.
- `flow` never reads a clock. `as_of` is an input.

## The policy

`SchedulingPolicy` in `flow/policy.py`: frozen, unknown fields refused, bounded lists.
`schema_version = "twinflow.policy/1"`, `id`, `version` (int, 1 or more), then these sections.

| Section | Settings | Default (same as today) |
|---|---|---|
| `objective` | `goal` (an `ObjectiveSpec`), `load_weights`, `menu_axes`, `tier_weights` {1, 2, 4}, `customer_tiers` (customer class to tier), `default_tier`, `stock_tier`, `rush_tier`, `expedite_tier`, `robustness_load_targets` | the `SchedulingProfile` and `ErpPolicy` defaults |
| `reschedule` | `on_machine_down`, `on_rush`, `on_scrap`, `on_late_outside`, `on_periodic` (each `replan`, `insert` for rush only, or `ignore`), `min_down_minutes`, `min_scrap_percent`, `min_outside_late_hours`, `every_hours`, `frozen_hours`, `frozen_tolerance_minutes`, `churn_weight`, `max_churn_percent`, `over_limit` (`flag` or `keep_previous`), `max_degradation`, `warm_rule`, `improver` | no frozen window, no limits |
| `solvers` | `daily`, `drum`, `what_if`, `reschedule` (each a tuple of pipelines), `budget_seconds` per job, `workers`, `params` by solver name, `tie_break`, `learning` (`off` or `table`) | `daily` and `what_if` = (`baseline`,), no drum |
| `constraints` | `overtime`, `alternate_machines`, `alternate_penalty_minutes`, `max_family_campaign`, `outside_vendor_swap` (`never` or `when_faster`), `drum_center` | overtime and alternates on, no campaign limit, no swap |
| `horizon` | `days`, `hard`, `due_at`, `shortage`, `po_grace_hours`, `shift_crossing`, `batch_shift_crossing` | the `ErpPolicy` defaults |

- `policy_ref(policy)` gives `{id, version, digest}`. The digest is SHA-256 of the canonical JSON.
- `PRESETS`: `default` (today), `due_date_basic` (daily `edd`), and `optimized_drum` (daily `edd`,
  drum `cpsat`, what-if `atcs->tabu`). `resolve(name_or_policy)` returns a policy or a named error.
- `to_profile(policy, job, as_of...)` in `flow/compile.py` copies settings into the engine's
  `PlanningProfile`. It copies and converts units. It computes nothing else.

## Engine options that the policy sets

| Option | Home | Meaning |
|---|---|---|
| `Problem.max_family_campaign: int or None` | model, `kernel/dispatch.py` | After N operations in a row of one setup family on a machine, the next one is from another family when one could start there; otherwise the campaign goes on. |
| `Feature.FAMILY_CAMPAIGN` | seam, features | Set when the limit is set. A solver that does not honor it is refused by name, never run as if the limit were absent. |
| `tie_break` param: `op_id`, `due`, `release`, `weight` | dispatch solvers | What decides between equal priorities. `op_id` is today and always the last resort. |
| `SchedulingProfile.expedite_class` | overrides | Tier an expedite override gives. 4 today. |
| `reschedule` params `max_degradation`, `warm_rule` | reactive | Today's constants become params with the same defaults. |
| `solve_with_drum(request, center_id, drum_pipelines, rest_pipelines, ...)` | `scheduling/drum.py` | Schedule the drum first, hold its machines and earliest starts, then plan the rest. Verified on the original problem. |
| `churn_percent(previous, schedule, tolerance)` | `scheduling/stability.py` | Share of still-open operations of the previous plan that moved. |
| `late_facts(...)`, `order_facts(...)` | `scheduling/explain.py` | Why a job is late, and why one operation ran before another, as facts with ids and seconds. |
| `ErpPolicy.use_alternates: bool = True` | erp | False keeps each operation on its most preferred machines. |
| `ErpPolicy.vendor_swap` and `RoutingOperation.outside_alternates` | erp | `when_faster` takes the shortest lead among the listed vendors. |

Stored digests must not change for a default value: a new field is left out of a digest's canonical
form while it holds its default.

## Operations

All in `twinflow.flow`, each taking `policy` as a preset name or a full policy:

- `plan(snapshot, policy, ...)`
- `react(snapshot, previous_plan, events, policy, ...)`: `decide(events, policy)` picks the action
  and gives a reason; `react` carries it out. The snapshot already holds the new facts.
- `what_if(snapshot, policy, scenarios)`: a scenario is a named alternate policy. The answer
  compares each one with the base plan.
- `explain_late(answer, order)` and `why_this_order(answer, first, second)`.

Every answer carries `source`: `engine`, `version`, `run_id`, `method`, `as_of`, and
`policy` = `{id, version, digest}`. Numbers leave as decimal strings.

## What stays in the engine

Numeric tolerances, size and safety limits, schema versions, and search tuning (tabu length, beam
width, cooling). Search tuning is reachable through `solvers.params` and is not a business setting.
