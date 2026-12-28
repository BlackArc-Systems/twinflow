"""Protected flow against release at order, on made-up job shops. Not a test; run it by hand:

    PYTHONPATH=src python tests/flow/bench_job_shop.py

A shop has five centers with one machine each, always open. Orders come in at random with a
route of 3 to 5 centers and a due day 3 to 12 days ahead. The machines are busy about 88 percent
of the time, and a step takes 0.7 to 1.6 times its standard hours, which no rule knows ahead.
The floor runs step by step here; twinflow is asked only what a planner would ask:

- `fifo`: every order starts when it comes in, and each machine takes the oldest order.
- `protected`: each day at 06:00 `release()` under `buffer_gate` says which orders may start, and
  each machine takes the first row of `dispatch_list()`.
- `no gate`: every order starts when it comes in, with `dispatch_list()`. It shows how much of the
  result comes from the sequence and how much from the gate.

The buffer ratio is picked on the tuning seeds: the most orders on time, then the least work on the
floor. The result is counted on held-out seeds only. Do not change the shop to change the result.
"""

from __future__ import annotations

import heapq
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any

from _flow_shop import AS_OF, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow import dispatch_list, release

CENTERS = ("CUT", "MILL", "DRILL", "WELD", "PACK")
MACHINES = {f"{center}-1": center for center in CENTERS}
ORDERS = 80
HOURS_BETWEEN_ORDERS = 3.6
TUNING_SEEDS = range(3)
HELD_OUT_SEEDS = range(100, 110)
RATIOS = (1.0, 2.0, 4.0, 8.0)
START = datetime.fromisoformat(AS_OF).replace(hour=0)
MORNING = 6.0


@dataclass
class Work:
    """One order. `hours` are the standard, `actual` what the floor will really take."""

    number: str
    arrives: float
    due: datetime
    route: tuple[str, ...]
    hours: tuple[float, ...]
    actual: tuple[float, ...]
    released: float | None = None
    done: int = 0
    running: bool = False
    finished: float | None = None


@dataclass
class Result:
    on_time: float
    in_process: float
    """Orders on the floor, on average, over the time in which orders come in."""
    lateness: float
    """Mean hours from the end of the due day to the finish; an early order counts below 0."""
    tardiness: float
    """The same, with an early order as 0."""

    def __str__(self) -> str:
        return (
            f"{self.on_time:6.1%} on time, {self.in_process:5.1f} on the floor, "
            f"lateness {self.lateness:7.1f} h, tardiness {self.tardiness:5.2f} h"
        )


def shop(seed: int) -> list[Work]:
    pick = random.Random(seed)  # noqa: S311 - made-up work, not a secret
    now, orders = 0.0, []
    for number in range(1, ORDERS + 1):
        now += pick.expovariate(1 / HOURS_BETWEEN_ORDERS)
        route = tuple(pick.sample(CENTERS, pick.randint(3, 5)))
        hours = tuple(float(pick.randint(1, 7)) for _ in route)
        due = START + timedelta(days=int(now // 24) + pick.randint(3, 12))
        actual = tuple(hour * pick.uniform(0.7, 1.6) for hour in hours)
        orders.append(Work(f"WO-{number}", now, due, route, hours, actual))
    return orders


def seen(orders: list[Work], now: float) -> ErpSnapshot:
    """What the ERP knows now: the open orders that have come in, at standard hours."""
    rows = []
    for work in orders:
        if work.arrives > now or work.finished is not None:
            continue
        steps = []
        for n, (center, hours) in enumerate(zip(work.route, work.hours, strict=True)):
            state: dict[str, Any] = {}
            if n < work.done:
                state = {"status": "complete", "qty_complete": 1.0, "qty_remaining": 0.0}
            elif n == work.done and work.running:
                state = {"status": "in_process", "current_machine_id": f"{center}-1"}
            steps.append(step(str((n + 1) * 10), hours, center, **state))
        status = "planned" if work.released is None else "released"
        rows.append(order(work.number, work.due.date().isoformat(), *steps, status=status))
    as_of = (START + timedelta(hours=now)).isoformat()
    return snapshot(*rows, machines=MACHINES, as_of=as_of)


Choose = Callable[[list[Work], list[Work], str, float], Work]


def oldest(_: list[Work], waiting: list[Work], __: str, ___: float) -> Work:
    return min(waiting, key=lambda work: work.arrives)


def by_buffer(policy: dict[str, Any]) -> Choose:
    def choose(orders: list[Work], waiting: list[Work], center: str, now: float) -> Work:
        if len(waiting) == 1:
            return waiting[0]
        answer = dispatch_list(seen(orders, now), center, policy)
        assert answer.status == "answered", answer.issues
        by_number = {work.number: work for work in waiting}
        return next(by_number[row.order] for row in answer.rows if row.order in by_number)

    return choose


def protected(ratio: float) -> dict[str, Any]:
    gate = {"release_rule": "buffer_gate", "buffer_ratio": ratio}
    return {"id": "protected", "version": 1, "flow_control": gate}


@dataclass(order=True)
class _Event:
    at: float
    rank: int
    kind: str = field(compare=False)
    work: Work | None = field(default=None, compare=False)


def run(seed: int, choose: Choose, gate: dict[str, Any] | None) -> Result:
    """Run the shop until every order is finished. Without `gate`, orders start as they come in."""
    orders = shop(seed)
    count = 0
    events: list[_Event] = []

    def add(at: float, kind: str, work: Work | None = None) -> None:
        nonlocal count
        count += 1
        heapq.heappush(events, _Event(at, count, kind, work))

    for work in orders:
        add(work.arrives, "arrives", work)
    if gate is not None:
        add(MORNING, "morning")
    while events:
        now = events[0].at
        while events and events[0].at == now:
            event = heapq.heappop(events)
            if event.kind == "arrives" and event.work is not None and gate is None:
                event.work.released = now
            elif event.kind == "ends" and event.work is not None:
                event.work.running = False
                event.work.done += 1
                if event.work.done == len(event.work.route):
                    event.work.finished = now
            elif event.kind == "morning" and gate is not None:
                _let_in(orders, gate, now)
                if any(work.released is None for work in orders):
                    add(now + 24, "morning")
        for center in CENTERS:
            here = [
                work
                for work in orders
                if work.released is not None
                and work.finished is None
                and work.route[work.done] == center
            ]
            if here and not any(work.running for work in here):
                chosen = choose(orders, here, center, now)
                chosen.running = True
                add(now + chosen.actual[chosen.done], "ends", chosen)
    return _result(orders)


def _let_in(orders: list[Work], gate: dict[str, Any], now: float) -> None:
    if not any(work.released is None and work.arrives <= now for work in orders):
        return
    answer = release(seen(orders, now), gate)
    assert answer.status == "answered", answer.issues
    may_start = {line.order for line in answer.release}
    for work in orders:
        if work.number in may_start:
            work.released = now


def _result(orders: list[Work]) -> Result:
    lateness, floor_hours = [], 0.0
    for work in orders:
        assert work.released is not None and work.finished is not None
        due = (work.due + timedelta(days=1) - START).total_seconds() / 3600
        lateness.append(work.finished - due)
        floor_hours += work.finished - work.released
    count = len(orders)
    return Result(
        on_time=sum(late <= 0 for late in lateness) / count,
        in_process=floor_hours / orders[-1].arrives,
        lateness=sum(lateness) / count,
        tardiness=sum(max(0.0, late) for late in lateness) / count,
    )


def mean(results: list[Result]) -> Result:
    names = [f.name for f in fields(Result)]
    return Result(**{n: sum(getattr(r, n) for r in results) / len(results) for n in names})


def main() -> None:
    began = time.perf_counter()
    tuned = {}
    for ratio in RATIOS:
        policy = protected(ratio)
        tuned[ratio] = mean([run(seed, by_buffer(policy), policy) for seed in TUNING_SEEDS])
        print(f"tuning  ratio {ratio:3.1f}: {tuned[ratio]}", flush=True)
    ratio = max(RATIOS, key=lambda r: (tuned[r].on_time, -tuned[r].in_process))
    policy = protected(ratio)
    print(f"picked ratio {ratio}. Held-out seeds: on time / orders on the floor")
    rules: dict[str, tuple[Choose, dict[str, Any] | None]] = {
        "fifo": (oldest, None),
        "protected": (by_buffer(policy), policy),
        "no gate": (by_buffer(policy), None),
    }
    found: dict[str, list[Result]] = {name: [] for name in rules}
    for seed in HELD_OUT_SEEDS:
        for name, (choose, gate) in rules.items():
            found[name].append(run(seed, choose, gate))
        cells = (f"{n} {r[-1].on_time:6.1%} / {r[-1].in_process:4.1f}" for n, r in found.items())
        print(f"seed {seed}: " + "   ".join(cells), flush=True)
    for name, results in found.items():
        print(f"mean {name:10}{mean(results)}")
    fifo, ours = mean(found["fifo"]), mean(found["protected"])
    better = ours.on_time > fifo.on_time, ours.in_process < fifo.in_process
    pairs = list(zip(found["protected"], found["fifo"], strict=True))
    both = sum(a.on_time > b.on_time and a.in_process < b.in_process for a, b in pairs)
    print(f"protected beats fifo on time: {better[0]}, on work in process: {better[1]}")
    print(f"it beats fifo on both in {both} of {len(pairs)} shops")
    print(f"{time.perf_counter() - began:.0f} s")


if __name__ == "__main__":
    main()
