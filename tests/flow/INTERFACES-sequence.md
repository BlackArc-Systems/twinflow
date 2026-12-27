# One scheduler: names the tests rely on (T-551)

For the builder of T-552. The Drumbeat SDD (COMP-001, ruling 8) fixes the behavior. This file fixes what it leaves open.
Every new field and setting has today's behavior as its default and is left out of a dump at that default (`exclude_if`). No stored digest changes.

## Policy settings (`twinflow.flow`)

| Setting | Values | Default | Engine field |
|---|---|---|---|
| `solvers.id_order` | `text`, `number` | `text` | param `id_order` of each daily solver that reads it, and `ErpPolicy.id_order` |
| `constraints.queue_time` | bool | true | `ErpPolicy.use_queue_time` |
| `horizon.keep_past_release` | bool | false | `ErpPolicy.keep_past_release` |
| `horizon.look_back_days` | 0 to 730 | 0 | `ErpPolicy.look_back_days` |
| `horizon.whole_seconds` | bool | false | `ErpPolicy.whole_seconds` |

- A backward plan is asked for with `flow_control.loading = "backward_then_forward"` only. `INTERFACES-flow-control.md` owns that setting. Each job then runs `latest_finish`, with `method_params["latest_finish"]` = the rule of that job's own solvers as `rule` (`baseline` gives `edd`), plus `id_order` when it is `number`. `source.method` of a daily plan is `daily/latest_finish`.
- A policy that names `latest_finish` in a solver slot is refused: `setting_given_twice`.
- `id_order = "number"` with no daily solver that reads it: `PolicyError` `id_order_unsupported`. With backward loading `latest_finish` reads it, so it is accepted.
- `id_order` inside `solvers.params`: `setting_given_twice`.
- For a composite (`atcs->tabu`) the param goes to the first solver, as `tie_break` does.
- No new preset. `tests/flow/test_policy.py` fixes the set.

## Engine (`twinflow.scheduling`)

### Solver `latest_finish`

- Deterministic. Registry family `construction`: `test_registry.py` and `test_tie_break.py` fix the members of `dispatch`, and it must not accept `tie_break`.
- Params: `rule` (a dispatch rule name, default `edd`) and `id_order`. Anything else gives status `UNKNOWN` and one issue `invalid_method_param`, path under `profile.method_params.latest_finish`, with the bad name in the message.
- It places work with time reversed: each step as late as the due date, the next step, the machines and the calendars allow. The rule is read from the back, so the finished sequence reads in rule order.
- `shift_crossing = "pause"` may cross closed time. `forbid` needs one open span.
- A step that runs now stays at now.
- A job that would start before now, or before its release, is taken out whole and placed forward from there, in the first gap that holds each step whole.
- A job with no due date is placed forward in the gaps. It is not in `moved_forward`.
- Locked and frozen steps (pins) keep their place, and the rest is as late as possible around them. Without this a backward plan cannot take a frozen previous plan.
- A due date after the end of the calendar is refused. In the flow answer: one hard issue `due_after_calendar` for the order, with its number as `record` and its number and due day (`2036-01-09`) in the message.
- Calendars run `min(4 x horizon.days, 730)` days from `as_of`, or `horizon.days` with `horizon.hard`. So a plant needs `horizon.days` of at least (days to its longest due date + 1) / 4, rounded up. The default of 56 reaches 224 days. A due date 365 days ahead needs 92. No setting reaches past 730 days.
- Work that never fits: `no_feasible_slot`, as today.
- A feature it does not support is refused by name through the seam.
- Do not add it to `honors_family_campaign`: `test_family_campaign.py` fixes that set.

### `Schedule.moved_forward`

`tuple[MovedForward, ...]`, with `MovedForward(job_id: str, needed_start: float | None)`. `needed_start` is the start the due date asked for, in seconds from now, so it is negative in the past. It is None when the calendars do not reach that far back.

### Param `id_order`

- Read by every solver that accepts `tie_break`, and by `latest_finish`.
- `number` reads each run of the digits 0 to 9 as a number. Ids that are equal that way go by text.
- It is the last resort only. It never overrules `tie_break`.
- Unknown value: `invalid_method_param`, message `id_order must be one of text, number`.
- `registry.accepts_id_order(name)`, exported as `scheduling.solver_accepts_id_order`.

### `Job.released_at: float | None = None`

Read only by `fifo`, in place of `release`. It may be negative. It never changes a start.

## Snapshot and builder (`twinflow.erp`)

`RoutingOperation` (so `OrderOperation` too):

- `wait_seconds: float = 0`, not negative. Treated like `move_seconds` everywhere: lag = wait + move + vendor lead + queue.
- `predecessors: tuple[Id, ...] | None = None`, unique, at most 50. None is the step before by sequence. `()` is no predecessor, and it stays in the dump.

Rules for a route with named predecessors:

- Each link has the wait and move time of its own predecessor.
- A finished predecessor no longer holds the step.
- A vendor step is passed through: the step after it follows the steps before it, plus the lead.
- A vendor branch at the start delays only the steps after it, not the whole order.
- Vendor branches side by side at the end: the longest one comes off the due date.
- Hard issues: `unknown_predecessor` (the step), `predecessor_cycle` (one for the order; a step that names itself is a cycle).
- `build_rush_job` follows the same rules.

`ErpPolicy`:

- `use_queue_time = false` leaves `queue_seconds` out of lags and out of the ready time of a first step.
- `keep_past_release = true` sets `Job.released_at` from the release date. `Job.release` stays 0 or later. An open order without a date: hard `no_release_date`.
- `look_back_days` gives calendars open time before now, as negative intervals. Needed for `needed_start`.
- `whole_seconds = true` rounds each duration up to a whole second when the problem is built: setup plus run as one step (after efficiency), the work left of a running step, queue, move, wait and vendor time, each on its own. Float dust does not count: 7.000000000000001 is 7. Rush jobs follow the same rule. Then every date is whole, if `as_of` is.
- `id_order` also decides the last tie for scarce material (`jobs_order`).

## Flow answers

`PlanAnswer.moved_forward: tuple[MovedOrder, ...]`, with `MovedOrder(order: str, needed_start: str | None)`, ISO text in plant time. Listed in id order (as `id_order` reads it). Left out of the JSON when empty, because a stored plan is part of the run id of the next one.

`source.run_id` hashes the snapshot digest, which keeps list order. The same shop with its lists in another order gives the same answer with another `run_id`.

## `sequence`

```python
# twinflow/flow/sequence.py, exported as twinflow.flow.sequence
def sequence(
    snapshot: ErpSnapshot,
    center: str,
    rule: str = "edd",
    policy: SchedulingPolicy | Mapping[str, Any] | str = "default",
) -> SequenceAnswer: ...


class SequenceAnswer:
    status: Literal["listed", "refused"]
    rows: tuple[SequenceRow, ...]
    not_ready: tuple[NotReady, ...]  # order, step, reason
    issues: tuple[Issue, ...]
    source: Source  # method "sequence/<rule>"


class SequenceRow:
    order: str
    step: str
    due: str | None  # the due day, "2026-01-07"
    hours: str  # "4.0000"
    critical_ratio: str | None  # only for rule critical_ratio
```

- The function has the name of its module. Import the function in `flow/__init__.py` after the module, so `flow.sequence` is the function.
- The math is engine code, reached through the facade. `flow` holds settings and orchestration only.
- Rules: `critical_ratio` (engine rule `cr`), `edd`, `fifo`, `spt`. Ties always read the order number as a number.
- `hours` is setup plus run on the fastest machine of the center, with its efficiency.
- Ratio = hours to the end of the due day / hours of work left. Work left is this step plus every step that follows from it, once. Steps side by side do not count. `remaining_shortest_run` counts them, so it is the wrong source.
- No work left: ratio None, last, even when overdue. No due date: last, with the soft issue `no_due_date`.
- 4 decimals, half even, in a decimal context of its own. `plan` needs the same: `answers.number_text` uses the caller's context today and crashes at a low precision.
- `fifo` always uses the true release dates.
- Standard queue time never hides a step.
- `not_ready` reasons, first match wins: `work order is on hold`, `is running`, `waits for step RST-1, RST-2`, `work order starts 2026-01-06`, `waits for material until <ISO time>`.
- Order of `not_ready`: order number, then step sequence.
- Refusals (one hard issue): `unknown_work_center` (record is the center), `unknown_rule` (message has `known: critical_ratio, edd, fifo, spt`), `no_release_date` (`fifo`, for an order that waits at this center). A snapshot with a hard issue is refused with those issues.

## When the stage 1 package goes (T-552)

- `tests/test_boundaries.py` has two tests that need modules in `src/twinflow/schedule_service/`. Change them and add the package to `DELETED_MODULES`.
- Write `erp/erp.schema.json` and `scheduling/problem.schema.json` again. Retire `docs/schedule-service.md`.
- A due date of 9999-12-31 crashes `erp/_jobs.py` `due_of` today (the day after does not exist).

## Not fixed here

- `whole_seconds` with an `as_of` that has part seconds: every date then has the same part. The tests use a whole `as_of`.
- `whole_seconds` with a machine that has its own setup times: round each one up too. No test covers it.
- The stage 1 limits of 5,000 orders and 10,000 steps are retired. The snapshot limits cover them.
