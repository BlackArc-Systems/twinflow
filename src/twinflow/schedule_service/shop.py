"""Join and check the ERP rows, then turn them into operations in whole seconds.

Clock times inside the engine are whole seconds from the start of the request (`Shop.zero`).
Work seconds round up, so a plan never promises time the work does not fit in; the open
seconds of a day round down, so it never uses capacity that is not there.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter

from twinflow.schedule_service.contract import (
    MAX_OPERATIONS,
    WEEKDAYS,
    CapacityException,
    InputProblem,
    RoutingStep,
    ScheduleInputError,
    ShopRows,
    WorkCenter,
    WorkOrder,
)
from twinflow.schedule_service.working_time import WorkingTime

HORIZON_DAYS = 1_095
"""Calendars reach this many days before and after the start of the plan."""

_DAY = 86_400


@dataclass(frozen=True, slots=True)
class Operation:
    """One open step of one work order."""

    work_order: str
    step: str
    center: str
    seconds: int
    due: int
    """Clock second at which the due day ends."""
    released: int
    """Clock second of the work order's start date, or 0 without one."""
    earliest: int
    """The step never starts before this, whatever its predecessors do."""
    work_left: int
    """Seconds of work in this step and every step that follows from it."""
    after: tuple[tuple[int, int], ...]
    """Open predecessors as (operation index, seconds to wait after its finish)."""
    rank: int
    """Position by work order number, then step sequence: breaks every tie."""


@dataclass(frozen=True, slots=True)
class Center:
    calendar: WorkingTime
    machines: int


@dataclass(frozen=True, slots=True)
class Shop:
    """A checked problem. An operation always comes after its predecessors."""

    zero: datetime
    operations: tuple[Operation, ...]
    centers: Mapping[str, Center]

    def moment(self, clock: int) -> datetime:
        return self.zero + timedelta(seconds=clock)

    def due_date(self, operation: Operation) -> date:
        """The due day itself: `due` is the midnight that ends it."""
        return self.moment(operation.due - 1).date()


def natural_key(number: str) -> tuple[list[str | int], str]:
    """Sort key that reads digits as numbers, so WO-9 comes before WO-10."""
    parts = re.split(r"([0-9]+)", number)
    return [int(part) if i % 2 else part for i, part in enumerate(parts)], number


def build_shop(
    rows: ShopRows,
    zero: datetime,
    *,
    only: tuple[str, ...] | None = None,
    include_queue: bool = False,
    need_start: bool = False,
) -> Shop:
    """Check `rows` and compile them; raises `ScheduleInputError` with every problem found."""
    if zero.microsecond:
        zero = zero.replace(microsecond=0) + timedelta(seconds=1)
    problems = _duplicates(rows)
    _raise_if_any(problems)

    wanted = None if only is None else set(only)
    orders = [o for o in rows.work_orders if wanted is None or o.number in wanted]
    centers = {center.number: center for center in rows.work_centers}
    routings: dict[str, list[RoutingStep]] = defaultdict(list)
    for step in sorted(rows.routing_steps, key=lambda s: s.sequence):
        routings[step.routing].append(step)
    used = {order.routing: routings.get(order.routing, []) for order in orders}

    known = {order.number for order in rows.work_orders}
    problems += [
        InputProblem(number, "work order is not in work_orders")
        for number in only or ()
        if number not in known
    ]
    problems += _exception_problems(rows.capacity_exceptions, centers)
    problems += _order_problems(orders, used, rows.rule if need_start else None)
    for routing, steps in used.items():
        problems += _routing_problems(routing, steps, centers)
    problems += _capacity_problems(centers, {s.center for steps in used.values() for s in steps})
    _raise_if_any(problems)

    count = sum(len(used[order.routing]) - len(set(order.completed_steps)) for order in orders)
    if count > MAX_OPERATIONS:
        raise ScheduleInputError(
            [InputProblem("work_orders", f"{count} open steps; the limit is {MAX_OPERATIONS}")]
        )
    special = {(e.center, e.date): e.hours for e in rows.capacity_exceptions}
    return Shop(
        zero=zero,
        operations=_operations(orders, used, centers, zero, include_queue),
        centers={
            number: Center(_calendar(centers[number], special, zero), int(centers[number].machines))
            for number in sorted({s.center for steps in used.values() for s in steps})
        },
    )


# --- checks ---------------------------------------------------------------------------------


def _raise_if_any(problems: list[InputProblem]) -> None:
    if problems:
        raise ScheduleInputError(problems)


def _duplicates(rows: ShopRows) -> list[InputProblem]:
    tables: Mapping[str, Iterable[WorkCenter | RoutingStep | WorkOrder | CapacityException]] = {
        "work_centers": rows.work_centers,
        "routing_steps": rows.routing_steps,
        "work_orders": rows.work_orders,
        "capacity_exceptions": rows.capacity_exceptions,
    }
    return [
        InputProblem(number, f"number appears twice in {table}")
        for table, records in tables.items()
        for number, times in Counter(record.number for record in records).items()
        if times > 1
    ]


def _exception_problems(
    exceptions: Iterable[CapacityException], centers: Mapping[str, WorkCenter]
) -> list[InputProblem]:
    problems = []
    seen: set[tuple[str, date]] = set()
    for item in exceptions:
        if item.center not in centers:
            message = f"work center {item.center} is not in work_centers"
            problems.append(InputProblem(item.number, message))
        elif (item.center, item.date) in seen:
            message = f"work center {item.center} already has an exception on {item.date}"
            problems.append(InputProblem(item.number, message))
        seen.add((item.center, item.date))
    return problems


def _order_problems(
    orders: Iterable[WorkOrder],
    routings: Mapping[str, list[RoutingStep]],
    rule_needing_start: str | None,
) -> list[InputProblem]:
    problems = []
    for order in orders:
        steps = {step.number for step in routings[order.routing]}
        if order.due is None:
            problems.append(InputProblem(order.number, "due date is missing"))
        if rule_needing_start and order.start is None:
            message = f"start date is missing; rule {rule_needing_start} orders work by it"
            problems.append(InputProblem(order.number, message))
        if not steps:
            message = f"routing {order.routing} has no steps in routing_steps"
            problems.append(InputProblem(order.number, message))
            continue
        problems += [
            InputProblem(
                order.number, f"completed step {done} is not a step of routing {order.routing}"
            )
            for done in order.completed_steps
            if done not in steps
        ]
    return problems


def _routing_problems(
    routing: str, steps: list[RoutingStep], centers: Mapping[str, WorkCenter]
) -> list[InputProblem]:
    numbers = {step.number for step in steps}
    problems = []
    for position, step in enumerate(steps):
        if step.center not in centers:
            message = f"work center {step.center} is not in work_centers"
            problems.append(InputProblem(step.number, message))
        if position and steps[position - 1].sequence == step.sequence:
            message = f"sequence {step.sequence} is already used in routing {routing}"
            problems.append(InputProblem(step.number, message))
        problems += [
            InputProblem(step.number, f"predecessor {before} is not a step of routing {routing}")
            for before in step.predecessors or ()
            if before not in numbers
        ]
    if not problems:
        try:
            _in_order(steps)
        except CycleError as error:
            cycle = " -> ".join(error.args[1])
            problems.append(InputProblem(routing, f"steps form a cycle: {cycle}"))
    return problems


def _capacity_problems(centers: Mapping[str, WorkCenter], used: set[str]) -> list[InputProblem]:
    problems = []
    for number, center in centers.items():
        if center.hours_per_shift * center.shifts_per_day > 24:
            message = "hours_per_shift times shifts_per_day is more than 24"
            problems.append(InputProblem(number, message))
        for field in ("hours_per_shift", "shifts_per_day", "machines", "efficiency"):
            if number in used and getattr(center, field) == 0:
                problems.append(InputProblem(number, f"work center has no capacity: {field} is 0"))
    return problems


# --- compiling ------------------------------------------------------------------------------


def _predecessors(steps: list[RoutingStep]) -> dict[str, tuple[str, ...]]:
    """Each step's predecessors; by default the one before it. `steps` is in sequence order."""
    found: dict[str, tuple[str, ...]] = {}
    previous: tuple[str, ...] = ()
    for step in steps:
        found[step.number] = previous if step.predecessors is None else step.predecessors
        previous = (step.number,)
    return found


def _in_order(steps: list[RoutingStep]) -> list[str]:
    """Step numbers with every predecessor first; raises `CycleError`."""
    return list(TopologicalSorter(_predecessors(steps)).static_order())


def _work_seconds(step: RoutingStep, order: WorkOrder, center: WorkCenter) -> int:
    run = Fraction(step.run_minutes_per_100) * Fraction(order.open_quantity) / 100
    standard_minutes = Fraction(step.setup_minutes) + run
    return math.ceil(standard_minutes * 60 * 100 / Fraction(center.efficiency))


def _clock(day: date, zero: datetime) -> int:
    """Midnight at the start of `day` as a clock second; works for any date up to year 9999."""
    into_day = zero.hour * 3600 + zero.minute * 60 + zero.second
    return (day.toordinal() - zero.toordinal()) * _DAY - into_day


def _operations(
    orders: list[WorkOrder],
    routings: Mapping[str, list[RoutingStep]],
    centers: Mapping[str, WorkCenter],
    zero: datetime,
    include_queue: bool,
) -> tuple[Operation, ...]:
    links = {routing: _predecessors(steps) for routing, steps in routings.items()}
    in_order = {routing: _in_order(steps) for routing, steps in routings.items()}
    operations: list[Operation] = []
    rank = 0
    for order in sorted(orders, key=lambda o: natural_key(o.number)):
        done = set(order.completed_steps)
        steps = {step.number: step for step in routings[order.routing] if step.number not in done}
        before = {n: [p for p in links[order.routing][n] if p in steps] for n in steps}
        seconds = {n: _work_seconds(s, order, centers[s.center]) for n, s in steps.items()}
        work_left = _work_left(seconds, before)
        ranks = {number: rank + i for i, number in enumerate(steps)}
        rank += len(steps)
        released = _clock(order.start, zero) if order.start else 0
        # A missing due date was refused above; the fallback only satisfies the type.
        due = _clock(order.due or date.max, zero) + _DAY
        index: dict[str, int] = {}
        for number in (n for n in in_order[order.routing] if n in steps):
            step = steps[number]
            queue = _seconds(step.queue_minutes) if include_queue else 0
            index[number] = len(operations)
            operations.append(
                Operation(
                    work_order=order.number,
                    step=number,
                    center=step.center,
                    seconds=seconds[number],
                    due=due,
                    released=released,
                    earliest=max(0, released) + (0 if before[number] else queue),
                    work_left=work_left[number],
                    after=tuple(
                        (
                            index[p],
                            _seconds(steps[p].wait_minutes)
                            + _seconds(steps[p].move_minutes)
                            + queue,
                        )
                        for p in before[number]
                    ),
                    rank=ranks[number],
                )
            )
    return tuple(operations)


def _seconds(minutes: Decimal) -> int:
    return math.ceil(Fraction(minutes) * 60)


def _work_left(seconds: Mapping[str, int], before: Mapping[str, list[str]]) -> dict[str, int]:
    """Work of each step plus every step downstream of it, counted once each."""
    following: dict[str, set[str]] = {number: {number} for number in seconds}
    for number in reversed(list(TopologicalSorter(before).static_order())):
        for previous in before[number]:
            following[previous] |= following[number]
    return {number: sum(seconds[n] for n in steps) for number, steps in following.items()}


def _calendar(
    center: WorkCenter, special: Mapping[tuple[str, date], Decimal], zero: datetime
) -> WorkingTime:
    """Daily windows from `HORIZON_DAYS` before `zero` to `HORIZON_DAYS` after it."""
    normal = Fraction(center.hours_per_shift) * Fraction(center.shifts_per_day)
    opens = _second_of_day(center.day_start)
    first = zero.date() - timedelta(days=HORIZON_DAYS)
    windows = []
    for offset in range(2 * HORIZON_DAYS + 1):
        day = first + timedelta(days=offset)
        works = WEEKDAYS[day.weekday()] in center.working_days
        hours = special.get((center.number, day), normal if works else Decimal(0))
        length = math.floor(Fraction(hours) * 3600)
        if length:
            start = _clock(day, zero) + opens
            windows.append((start, start + length))
    return WorkingTime(windows)


def _second_of_day(moment: time) -> int:
    return moment.hour * 3600 + moment.minute * 60 + moment.second
