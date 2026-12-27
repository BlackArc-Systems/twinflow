# Schedule service

Another system, such as an ERP, can ask Twinflow two scheduling questions from Python. It
sends plain rows and gets plain rows back. There is no server, file, database or clock
involved: the same request always gives the same answer, byte for byte.

```python
from twinflow.schedule_service import ScheduleInputError, plan, sequence

rows = {
    "as_of": "2026-01-05T08:00:00",
    "rule": "edd",
    "work_centers": [{"number": "WC-1", "hours_per_shift": "8", "day_start": "08:00:00"}],
    "routing_steps": [
        {
            "number": "RST-1",
            "routing": "RTG-1",
            "sequence": "10",
            "center": "WC-1",
            "setup_minutes": "30",
            "run_minutes_per_100": "90",
        },
    ],
    "work_orders": [
        {"number": "WO-1", "routing": "RTG-1", "open_quantity": "100", "due": "2026-01-09"},
    ],
}
queue = sequence({**rows, "center": "WC-1"})
schedule = plan({**rows, "direction": "forward"})
print(schedule.model_dump_json())
```

| Function | Question | Answer |
|---|---|---|
| `sequence(request)` | What runs next at this work center? | `rows`, `not_ready`, `source` |
| `plan(request)` | When does every open step start and finish? | `rows`, `late`, `moved_forward`, `source` |

A request is a mapping, or a `SequenceRequest` or `PlanRequest`. All fields and their limits
are in `src/twinflow/schedule_service/contract.py`. Unknown fields are refused.

## Rules

| `rule` | Runs first |
|---|---|
| `edd` | the earliest due date |
| `spt` | the shortest setup plus run time for this step |
| `critical_ratio` | the smallest (time left to due) / (work left) |
| `fifo` | the oldest work order `start` date, which every order must then have |

Ties go to the lower work order number, with digits read as numbers (WO-9 before WO-10).

For the critical ratio, time left is elapsed hours to the end of the due day. Work left is the
setup and run hours of this step and all steps after it. An overdue order has a negative
ratio. An order with no work left has none and goes last. A forward plan measures the ratio
again at each decision. A backward plan measures it once, at the plan start.

## Time and numbers

- Send numbers as Decimal strings. A float is refused. Answers write every number as a string.
- Times are plant local, with no timezone. The service does not adjust for daylight saving.
- Step time is `(setup + run x quantity / 100) / efficiency`, rounded **up** to a whole second.
  A day's open time is rounded **down** to a whole second.
- Shown hours and ratios have 4 decimal places, half to even. Ordering uses exact values.
- `due` means the end of that day.
- `wait_minutes` and `move_minutes` are clock time after a step, before the next one starts.
  They are not added after the last step.
- `queue_minutes` is ignored unless `include_queue_time` is true. A finite plan already makes
  jobs wait for a machine, so adding the standard queue as well counts the wait twice.

## Capacity

Each work center opens at `day_start` for `hours_per_shift` x `shifts_per_day` hours. It has
`machines` identical machines. A step uses one machine, stops when the center closes, and
goes on when it opens again. Once started, it is never interrupted by another job.

A capacity exception replaces the hours of one date, for each machine: `0` is closed.

**Check these two defaults.** `day_start` is 06:00, and `working_days` is all seven days. Send
the real values, or the plan can use a weekend when the plant is shut.

## Backward plans

A backward plan finishes each work order as late as its due date allows. Some orders cannot
work that way: they would have to start before the plan start, or before their own `start`
date. The service never places work in the past. It does this instead:

1. It takes the order out of the backward plan.
2. It plans the order forward from the plan start, in the gaps the other orders leave.
3. It lists the order in `moved_forward`, with `needed_start`: the start it would have needed.
   This is `null` when that time is more than 1,095 days before the plan start.

The order is also in `late` if it then finishes after its due day.

This is a quick method, not an optimiser. An order can be moved because another order took the
time it needed.

## Errors

Bad input raises `ScheduleInputError`. Its `problems` list has every problem found, each with
a `record` (the record number, or the request field) and a `message`. Examples: a missing or
cyclic predecessor, a work center with no capacity, a missing due date, an unknown rule, or
work that does not fit within 1,095 days.

## Source

Every answer has a `source`: `engine`, `version`, `method` (such as `plan/backward/edd`),
`as_of` and `run_id`. The run id is a hash of the engine version, the method and the whole
request.

## Size limits

One request can have 300 work centers, 20,000 routing steps, 5,000 work orders, 20,000
capacity exceptions and 10,000 open steps. Run time grows with the square of the longest queue
at one center. A plan of 1,800 steps over 25 centers takes well under a second. The worst
case, 10,000 steps at one center, took about 30 seconds on a busy laptop.

## Adding an algorithm

`rule` is looked up by name in `ALGORITHMS` in `schedule_service/algorithms.py`. An `Algorithm`
has a function that orders a queue and a function that plans a shop. A new one is a new entry,
and the request and the answer stay the same.

The service does not use the solvers in `twinflow.scheduling`. Those work in float seconds,
have no backward direction, and read a clock for their time budgets. This service must be
exact and must repeat byte for byte.
