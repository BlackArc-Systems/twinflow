# Flow control: names the tests rely on (T-557)

For the builder of T-558. The Drumbeat SDD fixes the behavior. This file fixes what it leaves open.

## Policy: section `flow_control` of `SchedulingPolicy`

| Setting | Values | Default |
|---|---|---|
| `release_rule` | `ReleaseRule`: `at_order`, `buffer_gate`, `rope` | `at_order` |
| `loading` | `Loading`: `forward`, `backward_then_forward` | `forward` |
| `buffer_ratio` | above 0, up to 100 | None |
| `shipping_buffer_hours` | above 0, up to 8784, in working hours | None |

- `ReleaseRule` and `Loading` are `Literal` aliases in `flow/policy.py`. `policies` can list them with `get_args`.
- The section is left out of the document at its default (`exclude_if`), so the default digest stays.
- Both buffer settings together: `setting_given_twice`. A buffer gate with no buffer is a valid policy.
- `constraint_buffer_hours` (above 0, up to 8784, default None) is the buffer in front of the drum. Only `rope` reads it.
- `loading` is the only way to ask for a backward plan. `latest_finish` (T-552) named in any stage of `solvers.daily`, `drum`, `what_if` or `reschedule` is always refused as `setting_given_twice`, with `loading` set or not, and the text points to `flow_control.loading`.
- `backward_then_forward` plans the daily and the what-if job with `latest_finish`. Its `rule` is the one dispatch rule of that job's solvers. `baseline` is no rule, so it gives `edd`. Several solvers or a pipeline: `loading_unsupported`.
- A scenario changes `flow_control.loading`. The section is out of the dump at its default, so `_scenario_policy` must put it back, as it does for `alerts`.

## Engine: `twinflow/scheduling/flow_control/`

The engine may not import `twinflow.erp`, so it takes plain frozen records. Seconds count from `as_of`.
`flow` may import engine names only from the `twinflow.scheduling` facade, so export them there.
Turning a snapshot into `FlowJob`s is math (efficiency, quantity left, calendars). Its home is `twinflow/erp/`.

```python
# buffers.py (every record: frozen, keyword only)
class FlowStep:
    step_id: str
    center_id: str | None  # None: at a vendor
    setup_seconds: float = 0.0
    run_seconds: float = 0.0
    move_seconds: float = 0.0
    done_share: float = 0.0  # finished share, 0 to 1
    vendor_seconds: float = 0.0  # clock time
    calendar: Intervals = None  # None: always open
    predecessors: tuple[str, ...] | None = None  # None: the step before it; (): none


class FlowJob:
    job_id: str
    due: float | None
    steps: tuple[FlowStep, ...]  # the whole route, finished steps too, cancelled steps not
    buffer_ratio: float | None = None  # the order's own


class BufferSettings:
    ratio: float | None = None
    shipping_buffer_seconds: float | None = None


class BufferStatus:
    buffer_seconds: float
    seconds_to_due: float  # working time, 0 when past due
    used: float  # not clamped: can be under 0 and over 1
    zone: Zone  # "green", "yellow", "red", "black"
    threat_level: float  # math.inf: no buffer left


class BufferRatioMissing(ValueError): ...  # the message names the job


def work_time(job) -> float: ...  # the whole route, finished steps too
def work_left(job) -> float: ...
def buffer_size(job, settings) -> float: ...
def buffer_status(job, settings, at) -> BufferStatus | None: ...  # None: no due date
def zone(used, *, past_due=False) -> Zone: ...
def threat_level(work_left_share, buffer_left_share) -> float: ...


# readiness.py
class StepData:  # one open step
    order: str
    step: str
    work_seconds: float | None  # setup + run; None or 0 is a missing time
    center_id: str | None
    has_calendar: bool
    outside: bool = False
    vendor_seconds: float | None = None


class StepActual:
    order: str
    step: str
    standard_seconds: float
    actual_seconds: float


class FinishedJob:
    order: str
    work_seconds: float
    lead_seconds: float  # real lead time, in working time


def readiness_report(steps, actuals, finished) -> Readiness: ...


# Readiness: grade, suggested_ratio (float or None), note, coverage (rows of name, passed, total)
# coverage names: times, center, calendar, complete, actuals
```

- **Spare time.** Walk back from the due date through the steps left, each in its own calendar, a vendor step in clock time. The spare time is the working time from now to that start, in the calendar of the first open plant step of the path that rules (see Routes). If the walk reaches now, the time that did not fit is negative spare time. Used = 1 - spare / buffer. With one calendar and no vendor this is the formula of the SDD.
- **Routes.** Every path is walked back. The one that needs the earliest start (on the clock) gives the spare time, the calendar of `seconds_to_due`, and the release date. If several paths do not fit, the largest shortfall counts. The buffer is the work time of the whole route. With named predecessors the steps may be listed in any order. A straight route gives the same numbers named or not.
- **Waits.** `wait_seconds` of a route step runs on the clock from the end of its step. It adds no work time and no buffer. A half done step still has its whole wait; a finished step holds nothing back. How the wait becomes `FlowStep`s is up to the builder; it is never a `next_center`. The wait after the last step does not count, in the plan or in the release date: it is the time before a next step.
- **Cancelled steps** add no work, wait, vendor time or buffer, and are not finished work in the threat level. The step after one follows what came before it.
- **Edges.** Allow for float noise at 1/3 and 2/3. At the due second the job is not past due yet.
- **The buffer keeps its size.** It is `work_time` x ratio, or the fixed hours. Only `used` reads the work left.
- **Zero buffer** (a job with no work of ours at all): used is 0 with spare time, else 1.
- **Grade.** `complete` (time, center and calendar on one step) decides the first part, not each check alone. No open steps is C. No actuals is B at best.
- **Within 25%** is 25% of the actual time.
- **Suggested ratio.** A job with no work time does not count. A median of 0 or less gives None.

## Flow: `twinflow/flow/release.py`

```python
def release(snapshot, policy, *, horizon_days=None, buffer_ratios=None): ...
def buffer_status(snapshot, policy, *, orders=None, buffer_ratios=None): ...
def dispatch_list(snapshot, center, policy, *, top_n=None, buffer_ratios=None): ...
```

- `buffer_ratios` maps an order to its own ratio, because `twinflow.erp/1` has no field for it.
- **Machine of a step.** The time and the calendar of a step are those of the fastest active machine of its own center (highest `efficiency`). On a tie it is the lowest machine id. Machines of other centers do not count, even as a preferred option.
- **Release date.** The latest start of the ruling path, less the buffer in that path's calendar: the moment when 0 of the buffer is used.
- Each answer has `status` (`answered` or `refused`), `issues` and `source`. Numbers are strings with three decimals.
- `source.method`: `release/<rule>`, `buffer_status`, `dispatch_list`.
- `release` answers `release`, `hold` and `blocked`, with rows of `order`, `release_by`, `reason`, `item`, `ready_on`. It lists orders with status `planned` or `on_hold`, by release date and then by order number as a number.
- `buffer_status` rows, worst first: `order`, `buffer` (`shipping`), `zone`, `buffer_used`, `buffer_hours`, `hours_to_due`.
- `dispatch_list` rows: `rank`, `order`, `step`, `zone`, `buffer_used`, `threat_level` (None: no buffer left, or no due date), `next_center`, `pinned` (the running step, always first), `material`, `ready_on`.
- `material` is None when the material is there, else `material_late` (with `ready_on`) or `material_short` (no date). It reads the material of the whole order and of the listed step, and never changes the rank.

| List | `reason` |
|---|---|
| release | `at_order`, `rush`, `release_date_reached`, `release_date_passed` (then `release_by` is now) |
| hold | `on_hold`, `no_due_date`, `due_after_calendar`, `before_release_date` |
| blocked | `material_late` (with `ready_on`), `material_short` |

One reason per row: on hold, then material that is not there by the release date, then the date. So an early order can be `blocked`, and the horizon never hides it. Material that comes on the release date is in time. Under `at_order`, or when the date has passed, the limit is now. With no due date, only `material_short` blocks. Material of any step blocks. Stock is shared out by `material_ready_times`.

Under `buffer_gate` an order with its `rush` flag is released with reason `rush` and `release_by` now, also with no due date, one after the calendars end, or no ratio. On hold and missing material still come first, and the limit for material is now.

`item` with several items missing: one that no supply covers first (`material_short`), else the one that arrives last (`material_late`, with its `ready_on`). On a tie it is the lowest item id. The step and the order of the list do not matter.

**Due after the calendars end** (4 x `horizon.days`, or `horizon.days` with `horizon.hard`):

- `release`: under `at_order`, released as always, and still named. Under `buffer_gate`, `hold` with a blank `release_by` and reason `due_after_calendar`. Only `material_short` blocks.
- `buffer_status` keeps the row. The due date counts as the end of the calendars.
- `plan` under `buffer_gate` plans it without the gate. A backward plan still refuses it.
- `release`, `buffer_status`, `dispatch_list` and a gated `plan` name it with a soft `due_after_calendar`. The message gives the lowest `horizon.days` that reaches the due date. Calendars stop at 730 days (366 with `horizon.hard`). Past that the message says `730 day limit` (or `366 day limit`) and names no setting.

| Issue | When |
|---|---|
| `buffer_ratio_missing` | an open order has no ratio and the policy has no buffer: refused, one issue per order |
| `buffer_ratio_invalid` | an order's own ratio is outside the limits of the policy setting |
| `no_due_date` | `buffer_status` leaves the order out and names it |
| `due_after_calendar` | the order is due after the calendars end: soft, see above |
| `order_not_found`, `center_not_found` | the question names an unknown record |

The message of `buffer_ratio_missing` says what to do: set `flow_control.buffer_ratio`, or fixed hours in `flow_control.shipping_buffer_hours`, on the policy.

`at_order` asks for a buffer too, although its rule does not use one: a release answer without a buffer cannot show what is at risk. T-558 puts this reason in `docs/flow-policy.md`.

Rank: no buffer left first (most used first), then the threat level, then the due date, then the order number as a number. An order with no due date is last.

## Plan under `buffer_gate`

`plan(..., buffer_ratios=None)` starts no `planned` order before its release date, forward or backward. Released and running orders are not touched.

- An order with no ratio is planned without the gate. The answer names it with a soft `buffer_ratio_missing`.
- An order with no due date has no release date, so it is planned without the gate. The answer names it with a soft `no_due_date`.
- The whole plan leaves standard queue time out, whatever `constraints.queue_time` says, because the buffer covers waiting. `at_order` follows `constraints.queue_time`.

The gate and `buffer_ratios` work the same in `plan`, `react` and `what_if` (base and every scenario). `react` and `what_if` take `buffer_ratios=None` too. A scenario that changes `flow_control` is not `same_as_base` when the plan reads it.

- `dispatch_list` shows every step whose predecessors are finished, each at its own center.
- The order of a `Rush` event, and in every job an order with its `rush` flag, is never held. Other unreleased orders stay gated.
- A step locked with a start, a step of the frozen window and a running step keep their place. Their order has started, so the gate does not hold its later steps. A plain release date on the job is not enough: with one, today's engine refuses the plan (`no_feasible_slot`).
- When the gate sets a start, the wait is cause `release` with the order as record, on every first step of the route. Material that comes later takes only the rest.
- An own ratio outside the limits refuses the plan with `buffer_ratio_invalid`.
- `buffer_ratios` goes into the run id only when it is given. Without it every run id stays as it is today.

## Late orders: `Explanation` gets `days_late` and `chain`

- `days_late`: days as a string, `0.000` when on time.
- `chain`: rows of `cause`, `record`, `hours`, `text`, from the last step back. The sentences of today do not change.

| `cause` | `record` | Engine fact today |
|---|---|---|
| `job_ahead` | the order in front | `machine_busy` |
| `calendar` | the machine | `calendar_closed` |
| `material` | the purchase order that completes the need | hidden in `release` |
| `release` | the order itself | `release` |
| `vendor` | the vendor | hidden in `predecessor`, or taken off the release or due date |
| `queue` (move and queue time) | the center of the step that waits | hidden in `predecessor` |

The tests do not fix names for crew, pin and unexplained waits. Give each its own cause, never one of these. The release date takes the wait up to itself; later material takes only the rest.

`Evidence.delays` is a tuple, maybe empty, on every new plan, and None on a plan stored before the field existed. With None, a release wait and a wait between two steps are `unexplained` with record None, the text leaves the possible causes open, and vendor time after the last step is not shown.

## Known limits

- **A vendor step beside the last plant step.** The engine has one due date for each job, so the vendor time comes off the due date of the whole order. Example: 4 h of work, then 24 h at a vendor beside 40 h of plant work, due in 60 h. The order ends at 44 h, on time, but the plan reports it 8 h late (44 - (60 - 24)). The release date counts each path by itself, so it can disagree with the plan here.
