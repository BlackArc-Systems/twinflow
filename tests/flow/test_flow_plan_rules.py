"""Rules every plan keeps, on random shops, and the same bytes for the same input.

The working spans and the loads are worked out here, day by day, without the engine's code.
"""

from __future__ import annotations

import os
import random
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from _rows_shop import MONDAY, WEEK, Row, order, planned, policy, shop_rows, snapshot_of

from twinflow import flow
from twinflow.flow.answers import PlanAnswer

RULES = ("edd", "spt", "critical_ratio", "fifo")
SEEDS = range(12)
DAY = timedelta(days=1)
START = date(2026, 1, 5)
CLOSE = 0.01
"""Seconds. The engine works in float seconds and shows times to the microsecond."""


def _random_shop(seed: int) -> Row:
    rng = random.Random(seed)  # noqa: S311 - seeded test data, not cryptography
    centers = [
        {
            "number": f"WC-{n}",
            "hours": rng.choice(["4", "7.5", "8", "15", "16", "22.5", "24"]),
            "machines": rng.choice([1, 1, 2, 3]),
            "efficiency": rng.choice(["100", "85", "110"]),
            "day_start": rng.choice(["00:00", "06:00", "22:00"]),
            "working_days": rng.choice([WEEK[:5], ("mon", "wed", "sat", "sun")]),
        }
        for n in range(1, 4)
    ]
    steps = []
    for r in range(1, 5):
        for s in range(1, rng.randint(2, 5)):
            before = [f"RST-{r}-{p}" for p in range(1, s) if rng.random() < 0.6]
            steps.append(
                {
                    "number": f"RST-{r}-{s}",
                    "routing": f"RTG-{r}",
                    "sequence": s * 10,
                    "center": f"WC-{rng.randint(1, 3)}",
                    "setup_minutes": str(rng.randint(0, 45)),
                    "run_minutes_per_100": str(rng.randint(1, 900)),
                    "move_minutes": str(rng.choice([0, 0, 20])),
                    "wait_minutes": str(rng.choice([0, 0, 90])),
                    "queue_minutes": str(rng.choice([0, 30])),
                    "predecessors": rng.choice([None, before]),
                }
            )
    orders = [
        {
            "number": f"WO-{n}",
            "routing": f"RTG-{rng.randint(1, 4)}",
            "due": (START + rng.randint(-3, 25) * DAY).isoformat(),
            "start": (START + rng.randint(-10, 6) * DAY).isoformat(),
            "open_quantity": str(rng.randint(1, 250)),
        }
        for n in range(1, 16)
    ]
    exceptions = [
        {
            "center": f"WC-{rng.randint(1, 3)}",
            "date": (START + d * DAY).isoformat(),
            "hours": rng.choice(["0", "0", "2.5", "12"]),
        }
        for d in rng.sample(range(0, 14), 4)
    ]
    return shop_rows(
        as_of="2026-01-05T09:17:00",
        work_centers=centers,
        routing_steps=steps,
        work_orders=orders,
        capacity_exceptions=exceptions,
    )


def _policy(rule: str, direction: str, *, queue_time: bool = False) -> Row:
    return policy(
        rule,
        backward=direction == "backward",
        solvers={"id_order": "number"},
        horizon={"keep_past_release": True},
        constraints={"queue_time": queue_time},
    )


def _open_spans(shop: Row, center: Row) -> list[tuple[datetime, datetime]]:
    special = {
        e["date"]: float(e["hours"])
        for e in shop["capacity_exceptions"]
        if e["center"] == center["number"]
    }
    spans = []
    for n in range(-5, 230):
        day = START + n * DAY
        normal = float(center["hours"]) if WEEK[day.weekday()] in center["working_days"] else 0.0
        hours = special.get(day.isoformat(), normal)
        opens = datetime.fromisoformat(f"{day.isoformat()}T{center['day_start']}:00")
        if hours:
            spans.append((opens, opens + timedelta(hours=hours)))
    return spans


def _worked(spans: list[tuple[datetime, datetime]], start: datetime, finish: datetime) -> float:
    return sum(max(0.0, (min(hi, finish) - max(lo, start)).total_seconds()) for lo, hi in spans)


def _before(item: Row, steps: dict[str, Row]) -> list[str]:
    if item["predecessors"] is not None:
        return list(item["predecessors"])
    earlier = [
        s
        for s in steps.values()
        if s["routing"] == item["routing"] and s["sequence"] < item["sequence"]
    ]
    return [max(earlier, key=lambda s: s["sequence"])["number"]] if earlier else []


def _check(shop: Row, answer: PlanAnswer, *, queue_time: bool) -> None:
    centers = {c["number"]: c for c in shop["work_centers"]}
    steps = {s["number"]: s for s in shop["routing_steps"]}
    orders = {o["number"]: o for o in shop["work_orders"]}
    spans = {number: _open_spans(shop, c) for number, c in centers.items()}
    slack = timedelta(seconds=CLOSE)
    times = {
        (r.order, r.step): tuple(
            datetime.fromisoformat(text).replace(tzinfo=None) for text in (r.start, r.finish)
        )
        for r in answer.rows
    }
    assert set(times) == {
        (o["number"], s["number"])
        for o in orders.values()
        for s in steps.values()
        if s["routing"] == o["routing"]
    }

    begin = datetime.fromisoformat(shop["as_of"])
    for (number, step_number), (start, finish) in times.items():
        item, wo = steps[step_number], orders[number]
        assert start >= begin - slack
        assert start >= datetime.fromisoformat(wo["start"]) - slack
        # The step gets exactly its work, all of it in open time.
        run = float(item["run_minutes_per_100"]) * float(wo["open_quantity"]) / 100
        percent = float(centers[item["center"]]["efficiency"])
        needed = (float(item["setup_minutes"]) + run) * 60 * 100 / percent
        assert _worked(spans[item["center"]], start, finish) == pytest.approx(needed, abs=CLOSE)
        # Each predecessor finishes, then wait, move and queue time pass.
        for previous in _before(item, steps):
            lag = int(steps[previous]["wait_minutes"]) + int(steps[previous]["move_minutes"])
            lag += int(item["queue_minutes"]) if queue_time else 0
            assert start >= times[(number, previous)][1] + timedelta(minutes=lag) - slack

    # No machine runs two jobs at once.
    loads: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for r in answer.rows:
        loads[r.machine].append(times[(r.order, r.step)])
    for load in loads.values():
        load.sort()
        for (_, finish), (start, _) in zip(load, load[1:], strict=False):
            assert start >= finish - slack

    ends = {n: max(f for (wo, _), (_, f) in times.items() if wo == n) for n in orders}
    due = {n: datetime.fromisoformat(o["due"]) + DAY for n, o in orders.items()}
    assert {r.order for r in answer.late_orders} == {n for n in orders if ends[n] > due[n] + slack}


@pytest.mark.parametrize("direction", ["forward", "backward"])
@pytest.mark.parametrize("rule", RULES)
def test_random_plans_keep_every_shop_rule(rule: str, direction: str) -> None:
    reported = 0
    for seed in SEEDS:
        shop, queue_time = _random_shop(seed), seed % 3 == 0
        answer = planned(shop, _policy(rule, direction, queue_time=queue_time))
        _check(shop, answer, queue_time=queue_time)
        moved = {m.order for m in answer.moved_forward}
        reported += len(moved)
        # Every late order of a backward plan is explained by a move; a forward plan moves none.
        if direction == "backward":
            assert {r.order for r in answer.late_orders} <= moved
    assert (reported > 0) == (direction == "backward")


def _without_run_id(answer: Any) -> dict[str, Any]:
    """The whole answer but `source.run_id`: that one hashes the snapshot, list order included."""
    data = answer.model_dump(mode="json")
    del data["source"]["run_id"]
    return data


def test_row_order_of_the_input_does_not_change_the_plan() -> None:
    shop = _random_shop(5)
    lists = ("work_centers", "routing_steps", "work_orders", "capacity_exceptions")
    turned = {**shop, **{name: shop[name][::-1] for name in lists}}
    first, second = (planned(rows, _policy("edd", "backward")) for rows in (shop, turned))
    assert _without_run_id(first) == _without_run_id(second)


def test_row_order_of_the_input_does_not_change_the_queue() -> None:
    shop = _random_shop(5)
    turned = {**shop, "work_orders": shop["work_orders"][::-1]}
    first, second = (flow.sequence(snapshot_of(rows), "WC-2", "edd") for rows in (shop, turned))
    assert first.rows and _without_run_id(first) == _without_run_id(second)


def test_same_input_gives_identical_bytes_in_a_fresh_process() -> None:
    script = (
        "import sys\n"
        "from test_flow_plan_rules import _policy, _random_shop\n"
        "from _rows_shop import planned, snapshot_of\n"
        "from twinflow import flow\n"
        "shop = _random_shop(3)\n"
        "plan = planned(shop, _policy('critical_ratio', 'backward'))\n"
        "queue = flow.sequence(snapshot_of(shop), 'WC-1', 'critical_ratio')\n"
        "sys.stdout.write(plan.model_dump_json() + queue.model_dump_json())\n"
    )

    def run(seed: str) -> str:
        paths = [str(Path(__file__).parent), os.environ.get("PYTHONPATH", "")]
        done = subprocess.run(  # noqa: S603 - fixed interpreter and script, no shell
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "PYTHONHASHSEED": seed,
                "PYTHONPATH": os.pathsep.join(filter(None, paths)),
            },
        )
        assert done.returncode == 0, done.stderr[-2000:]
        return done.stdout

    here = planned(_random_shop(3), _policy("critical_ratio", "backward")).model_dump_json()
    first, second = run("1"), run("2")
    assert first == second
    assert first.startswith(here)


def test_the_run_id_follows_the_policy_and_the_input() -> None:
    # The policy keeps past release dates, so the order needs one.
    released = [order("WO-1", "RTG-1", "2026-01-09", start="2026-01-02")]

    def run_id(chosen: dict[str, Any], as_of: str = MONDAY) -> str:
        return planned(shop_rows(work_orders=released, as_of=as_of), chosen).source.run_id

    base = run_id(_policy("edd", "backward"))
    assert run_id(_policy("edd", "backward")) == base
    assert run_id(_policy("spt", "backward")) != base
    assert run_id(_policy("edd", "forward")) != base
    assert run_id(_policy("edd", "backward"), as_of=MONDAY.replace("08", "09")) != base
