"""Finite capacity placement by a priority rule, forward or backward.

Forward: whenever a machine is free and work is waiting, the rule picks what runs next.
Backward: the same engine with time reversed. It places the last job of each machine first,
so each step ends as late as its due date, its next step and the machines allow. The rule is
then read from the back, so the finished sequence still reads in rule order.

A work order whose backward placement would begin before the plan (or before its own start
date) is taken out and planned forward from the plan start, in the gaps the others left. It
is reported in `Placement.moved`; nothing is ever placed in the past.
"""

from __future__ import annotations

from bisect import insort
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from heapq import heappop, heappush

from twinflow.schedule_service.contract import InputProblem, ScheduleInputError
from twinflow.schedule_service.shop import HORIZON_DAYS, Center, Operation, Shop
from twinflow.schedule_service.working_time import WorkingTime

Priority = tuple[int, ...]
Rule = Callable[[Operation, int], Priority]
"""`rule(operation, now)`: the smallest goes first. `now` is a clock second."""
Choose = Callable[[list[int], int], int]


@dataclass(frozen=True, slots=True)
class Span:
    """Where a step runs, in clock seconds; closed time inside it is not worked."""

    start: int
    finish: int
    machine: int


@dataclass(frozen=True, slots=True)
class Placement:
    """A span per operation, and the work orders moved forward with the start they needed."""

    spans: tuple[Span, ...]
    moved: Mapping[str, int | None] = field(default_factory=dict)


def plan_forward(shop: Shop, rule: Rule) -> Placement:
    operations = shop.operations
    calendars = {name: center.calendar.from_clock(0) for name, center in shop.centers.items()}
    follows: list[list[tuple[int, int]]] = [[] for _ in operations]
    for index, operation in enumerate(operations):
        for before, lag in operation.after:
            follows[before].append((index, lag))

    def choose(waiting: list[int], now: int) -> int:
        return min(waiting, key=lambda i: (rule(operations[i], now), operations[i].rank))

    spans = _run(shop, calendars, [o.earliest for o in operations], follows, choose)
    for operation, span in zip(operations, spans, strict=True):
        if span is None:
            raise _beyond_horizon(operation)
    return Placement(tuple(span for span in spans if span is not None))


def plan_backward(shop: Shop, rule: Rule) -> Placement:
    operations = shop.operations
    far = [o for o in operations if o.due > HORIZON_DAYS * 86_400]
    if far:
        raise _due_beyond_horizon(shop, far)
    calendars = {name: center.calendar.reversed() for name, center in shop.centers.items()}

    def choose(waiting: list[int], now: int) -> int:
        return max(waiting, key=lambda i: (rule(operations[i], 0), operations[i].rank))

    wanted = _run(
        shop, calendars, [-o.due for o in operations], [list(o.after) for o in operations], choose
    )
    kept: dict[int, Span] = {}
    needed: dict[str, int | None] = {}
    for order, indexes in _by_order(operations).items():
        spans = {i: Span(-s.finish, -s.start, s.machine) for i in indexes if (s := wanted[i])}
        if len(spans) == len(indexes) and all(
            spans[i].start >= operations[i].earliest for i in indexes
        ):
            kept.update(spans)
        else:
            complete = len(spans) == len(indexes)
            needed[order] = min(s.start for s in spans.values()) if complete else None
    _place_in_gaps(shop, rule, kept, set(needed))
    return Placement(tuple(kept[i] for i in range(len(operations))), needed)


def _by_order(operations: Sequence[Operation]) -> dict[str, list[int]]:
    found: dict[str, list[int]] = defaultdict(list)
    for index, operation in enumerate(operations):
        found[operation.work_order].append(index)
    return found


def _beyond_horizon(operation: Operation) -> ScheduleInputError:
    message = (
        f"step {operation.step} does not fit at work center {operation.center} "
        f"within {HORIZON_DAYS} days of the plan start"
    )
    return ScheduleInputError([InputProblem(operation.work_order, message)])


def _due_beyond_horizon(shop: Shop, far: list[Operation]) -> ScheduleInputError:
    days = {operation.work_order: shop.due_date(operation) for operation in far}
    return ScheduleInputError(
        [
            InputProblem(order, f"due {day} is more than {HORIZON_DAYS} days after the plan start")
            for order, day in days.items()
        ]
    )


# --- the engine -----------------------------------------------------------------------------


class _Line:
    """The queue and the machines of one center, in work positions (see `WorkingTime`)."""

    def __init__(self, calendar: WorkingTime, machines: int) -> None:
        self.calendar = calendar
        self.free = [(0, machine) for machine in range(machines)]
        self.arriving: list[tuple[int, int]] = []
        self.waiting: list[int] = []
        self.position = 0

    def next_start(self) -> int | None:
        """Clock time of this center's next decision; None when nothing can be placed."""
        position = self._next_position()
        return None if position is None else self.calendar.start_clock(position)

    def _next_position(self) -> int | None:
        free = max(self.position, self.free[0][0])
        if self.waiting:
            return free
        return max(free, self.arriving[0][0]) if self.arriving else None

    def place(self, choose: Choose, seconds: Callable[[int], int]) -> tuple[int, Span] | None:
        """Let the rule pick one waiting operation and give it the first free machine.

        None when the pick does not finish before the calendar ends.
        """
        position = self._next_position()
        start = self.next_start()
        if position is None or start is None:
            return None
        self.position = position
        while self.arriving and self.arriving[0][0] <= position:
            self.waiting.append(heappop(self.arriving)[1])
        index = choose(self.waiting, start)
        self.waiting.remove(index)
        _, machine = heappop(self.free)
        end = position + seconds(index)
        heappush(self.free, (end, machine))
        finish = self.calendar.finish_clock(end) if end > position else start
        return None if finish is None else (index, Span(start, finish, machine))


def _run(
    shop: Shop,
    calendars: Mapping[str, WorkingTime],
    ready: list[int],
    follows: Sequence[Sequence[tuple[int, int]]],
    choose: Choose,
) -> list[Span | None]:
    """Place operations in time order. One the calendar has no room for stays None, and so
    does everything that follows it."""
    operations = shop.operations
    lines = {name: _Line(calendars[name], c.machines) for name, c in shop.centers.items()}
    ready = list(ready)
    open_links = [0] * len(operations)
    for links in follows:
        for index, _ in links:
            open_links[index] += 1

    def arrive(index: int) -> None:
        line = lines[operations[index].center]
        heappush(line.arriving, (line.calendar.position(ready[index]), index))

    for index, count in enumerate(open_links):
        if count == 0:
            arrive(index)
    spans: list[Span | None] = [None] * len(operations)
    due_next = {name: line.next_start() for name, line in lines.items()}
    while upcoming := [(clock, name) for name, clock in due_next.items() if clock is not None]:
        name = min(upcoming)[1]
        placed = lines[name].place(choose, lambda i: operations[i].seconds)
        touched = {name}
        if placed is not None:
            index, span = placed
            spans[index] = span
            for following, lag in follows[index]:
                ready[following] = max(ready[following], span.finish + lag)
                open_links[following] -= 1
                if open_links[following] == 0:
                    arrive(following)
                    touched.add(operations[following].center)
        for changed in touched:
            due_next[changed] = lines[changed].next_start()
    return spans


# --- filling gaps ---------------------------------------------------------------------------


def _place_in_gaps(shop: Shop, rule: Rule, kept: dict[int, Span], orders: set[str]) -> None:
    """Add each of `orders` to `kept`, first gap that fits, in rule order of its first step."""
    operations = shop.operations
    calendars = {name: center.calendar.from_clock(0) for name, center in shop.centers.items()}
    busy = _busy(shop.centers, calendars, operations, kept)
    groups = {order: i for order, i in _by_order(operations).items() if order in orders}

    def order_priority(order: str) -> tuple[Priority, int]:
        first = (operations[i] for i in groups[order] if not operations[i].after)
        return min((rule(o, 0), o.rank) for o in first)

    for order in sorted(groups, key=order_priority):
        for index in groups[order]:
            operation = operations[index]
            ready = max(
                [
                    operation.earliest,
                    *(kept[before].finish + lag for before, lag in operation.after),
                ]
            )
            calendar = calendars[operation.center]
            position = calendar.position(ready)
            begin, machine = min(
                (_first_gap(taken, position, operation.seconds), machine)
                for machine, taken in enumerate(busy[operation.center])
            )
            end = begin + operation.seconds
            start = calendar.start_clock(begin)
            finish = calendar.finish_clock(end) if operation.seconds else start
            if start is None or finish is None:
                raise _beyond_horizon(operation)
            kept[index] = Span(start, finish, machine)
            if operation.seconds:
                insort(busy[operation.center][machine], (begin, end))


def _busy(
    centers: Mapping[str, Center],
    calendars: Mapping[str, WorkingTime],
    operations: Sequence[Operation],
    kept: Mapping[int, Span],
) -> dict[str, list[list[tuple[int, int]]]]:
    """Per center and machine, the sorted work positions already taken."""
    busy: dict[str, list[list[tuple[int, int]]]] = {
        name: [[] for _ in range(center.machines)] for name, center in centers.items()
    }
    for index, span in kept.items():
        operation = operations[index]
        if operation.seconds:
            begin = calendars[operation.center].position(span.start)
            busy[operation.center][span.machine].append((begin, begin + operation.seconds))
    for machines in busy.values():
        for taken in machines:
            taken.sort()
    return busy


def _first_gap(taken: list[tuple[int, int]], position: int, seconds: int) -> int:
    """First position at or after `position` with `seconds` free before the next job."""
    for begin, end in taken:
        if position + seconds <= begin:
            break
        position = max(position, end)
    return position
