"""Rules every plan must keep, on random shops, plus determinism and the algorithm seam."""

from __future__ import annotations

import json
import math
import os
import random
import subprocess
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Any

import pytest
from _schedule_rows import Row, plan_rows, single_step_orders

from twinflow.schedule_service import PlanRequest, algorithms, plan, sequence

RULES = ("edd", "spt", "critical_ratio", "fifo")
DAY = timedelta(days=1)


def _random_shop(seed: int) -> Row:
    rng = random.Random(seed)  # noqa: S311 - seeded test data, not cryptography
    centers = [
        {
            "number": f"WC-{n}",
            "hours_per_shift": rng.choice(["4", "7.5", "8"]),
            "shifts_per_day": rng.choice(["1", "2", "3"]),
            "machines": rng.choice(["1", "1", "2", "3"]),
            "efficiency": rng.choice(["100", "85", "110"]),
            "day_start": rng.choice(["00:00:00", "06:00:00", "22:00:00"]),
            "working_days": rng.choice(
                [["mon", "tue", "wed", "thu", "fri"], ["mon", "wed", "sat", "sun"]]
            ),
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
                    "sequence": str(s * 10),
                    "center": f"WC-{rng.randint(1, 3)}",
                    "setup_minutes": str(rng.randint(0, 45)),
                    "run_minutes_per_100": str(rng.randint(0, 900)),
                    "move_minutes": str(rng.choice([0, 0, 20])),
                    "wait_minutes": str(rng.choice([0, 0, 90])),
                    "queue_minutes": str(rng.choice([0, 30])),
                    "predecessors": rng.choice([None, before]),
                }
            )
    today = date(2026, 1, 5)
    orders = [
        {
            "number": f"WO-{n}",
            "routing": f"RTG-{rng.randint(1, 4)}",
            "due": (today + rng.randint(-3, 25) * DAY).isoformat(),
            "start": (today + rng.randint(-10, 6) * DAY).isoformat(),
            "open_quantity": str(rng.randint(1, 250)),
        }
        for n in range(1, 16)
    ]
    days = rng.sample(range(0, 14), 4)
    exceptions = [
        {
            "number": f"CAPX-{i}",
            "center": f"WC-{rng.randint(1, 3)}",
            "date": (today + d * DAY).isoformat(),
            "hours": rng.choice(["0", "0", "2.5", "12"]),
        }
        for i, d in enumerate(days)
    ]
    return {
        "as_of": "2026-01-05T09:17:00",
        "include_queue_time": rng.random() < 0.3,
        "work_centers": centers,
        "routing_steps": steps,
        "work_orders": orders,
        "capacity_exceptions": exceptions,
    }


def _open_spans(shop: Row, center: Row) -> list[tuple[datetime, datetime]]:
    """Working spans of one center, built here day by day, not with the engine's code."""
    names = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    special = {
        e["date"]: float(e["hours"])
        for e in shop["capacity_exceptions"]
        if e["center"] == center["number"]
    }
    normal = float(center["hours_per_shift"]) * int(center["shifts_per_day"])
    spans = []
    for n in range(-5, 400):
        day = date(2026, 1, 5) + n * DAY
        works = names[day.weekday()] in center["working_days"]
        hours = special.get(day.isoformat(), normal if works else 0.0)
        opens = datetime.fromisoformat(f"{day.isoformat()}T{center['day_start']}")
        if hours:
            spans.append((opens, opens + timedelta(hours=hours)))
    return spans


def _worked(spans: list[tuple[datetime, datetime]], start: datetime, finish: datetime) -> int:
    total = sum(
        (max(timedelta(0), min(hi, finish) - max(lo, start)) for lo, hi in spans), timedelta(0)
    )
    return int(total.total_seconds())


def _check(shop: Row, answer: Any) -> None:
    centers = {c["number"]: c for c in shop["work_centers"]}
    steps = {s["number"]: s for s in shop["routing_steps"]}
    orders = {o["number"]: o for o in shop["work_orders"]}
    spans = {number: _open_spans(shop, c) for number, c in centers.items()}
    rows = {(r.work_order, r.step): r for r in answer.rows}
    wanted = {
        (o["number"], s["number"])
        for o in orders.values()
        for s in steps.values()
        if s["routing"] == o["routing"]
    }
    assert set(rows) == wanted

    begin = datetime.fromisoformat(shop["as_of"])
    loads: dict[str, list[Any]] = defaultdict(list)
    for (number, step_number), row in rows.items():
        item, wo = steps[step_number], orders[number]
        machine_group = centers[item["center"]]
        loads[item["center"]].append(row)
        assert row.planned_start >= begin
        assert row.planned_start >= datetime.fromisoformat(wo["start"])
        # The step gets exactly its work, all of it in open time, and is open at both ends.
        minutes = (
            Fraction(item["setup_minutes"])
            + Fraction(item["run_minutes_per_100"]) * Fraction(wo["open_quantity"]) / 100
        )
        needed = math.ceil(minutes * 60 * 100 / Fraction(machine_group["efficiency"]))
        open_spans = spans[item["center"]]
        assert _worked(open_spans, row.planned_start, row.planned_finish) == needed
        if needed:
            assert any(lo <= row.planned_start < hi for lo, hi in open_spans)
            assert any(lo < row.planned_finish <= hi for lo, hi in open_spans)
        # Predecessors finish, then wait and move time pass.
        before = item["predecessors"]
        if before is None:
            earlier = [
                s
                for s in steps.values()
                if s["routing"] == item["routing"] and int(s["sequence"]) < int(item["sequence"])
            ]
            before = [max(earlier, key=lambda s: int(s["sequence"]))["number"]] if earlier else []
        for previous in before:
            lag = int(steps[previous]["wait_minutes"]) + int(steps[previous]["move_minutes"])
            lag += int(item["queue_minutes"]) if shop["include_queue_time"] else 0
            ready = rows[(number, previous)].planned_finish + timedelta(minutes=lag)
            assert row.planned_start >= ready

    # No machine is double booked: never more running steps than machines.
    for number, group in loads.items():
        machines = int(centers[number]["machines"])
        for row in group:
            running = [r for r in group if r.planned_start <= row.planned_start < r.planned_finish]
            assert len(running) <= machines
        ordered = sorted(group, key=lambda r: r.sequence)
        assert [int(r.sequence) for r in ordered] == list(range(1, len(group) + 1))
        starts = [r.planned_start for r in ordered]
        assert starts == sorted(starts)

    late = {
        n
        for n, o in orders.items()
        if max((r.planned_finish for r in answer.rows if r.work_order == n), default=begin)
        > datetime.fromisoformat(o["due"]) + DAY
    }
    assert set(answer.late) == late


@pytest.mark.parametrize("direction", ["forward", "backward"])
@pytest.mark.parametrize("rule", RULES)
def test_random_plans_keep_every_shop_rule(rule: str, direction: str) -> None:
    for seed in range(40):
        shop = _random_shop(seed)
        answer = plan({**shop, "rule": rule, "direction": direction})
        _check(shop, answer)
        moved = {m.work_order for m in answer.moved_forward}
        if direction == "forward":
            assert not moved
        else:
            assert set(answer.late) <= moved


def test_same_input_gives_identical_bytes_in_a_fresh_process() -> None:
    request = {**_random_shop(3), "rule": "critical_ratio", "direction": "backward"}
    script = (
        "import json, sys\n"
        "from twinflow.schedule_service import plan\n"
        "sys.stdout.write(plan(json.load(sys.stdin)).model_dump_json())\n"
    )
    outputs = {
        subprocess.run(  # noqa: S603 - fixed interpreter and script, no shell
            [sys.executable, "-c", script],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        ).stdout
        for seed in ("1", "2")
    }
    assert outputs == {plan(request).model_dump_json()}


def test_row_order_of_the_input_does_not_change_the_plan() -> None:
    request = {**_random_shop(5), "rule": "edd", "direction": "backward"}
    lists = ("work_centers", "routing_steps", "work_orders", "capacity_exceptions")
    shuffled = {**request, **{name: request[name][::-1] for name in lists}}
    first, second = plan(request), plan(shuffled)
    assert (first.rows, first.late, first.moved_forward) == (
        second.rows,
        second.late,
        second.moved_forward,
    )


def test_run_id_follows_the_input() -> None:
    first = plan(plan_rows())
    assert plan(PlanRequest.model_validate(plan_rows())) == first
    assert plan(plan_rows(rule="spt")).source.run_id != first.source.run_id


def test_a_new_algorithm_is_found_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    longest = algorithms.priority_rule("lpt", lambda operation, now: -operation.seconds)
    monkeypatch.setitem(algorithms.ALGORITHMS, "lpt", longest)
    jobs = single_step_orders(("WO-1", "60", "2026-01-09"), ("WO-2", "120", "2026-01-09"))
    answer = plan(plan_rows(rule="lpt", **jobs))
    assert [row.work_order for row in answer.rows] == ["WO-2", "WO-1"]
    assert answer.source.method == "plan/forward/lpt"
    listed = sequence(
        {k: v for k, v in plan_rows(rule="lpt", center="WC-1", **jobs).items() if k != "direction"}
    )
    assert [row.work_order for row in listed.rows] == ["WO-2", "WO-1"]
