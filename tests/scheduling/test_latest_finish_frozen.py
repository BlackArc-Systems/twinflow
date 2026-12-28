"""`latest_finish` around fixed steps: the shapes of shop where it found no plan at first.

A step can be fixed to one start (a lock, or a frozen zone) or to a window of starts. The
narrow ones must get their place first, and a step without work still needs its moment.
"""

from __future__ import annotations

from typing import Any

from kernel_cases import machine, op, request_from

from twinflow.scheduling import registry
from twinflow.scheduling.solver import solve

NAME = "latest_finish"


def _job(name: str, run: float, due: float | None = None, **step: Any) -> dict[str, Any]:
    return {"id": name, "due": due, "operations": [op(f"{name}:1", {"M": run}, **step)]}


def _lock(name: str, start: float) -> dict[str, Any]:
    return {
        "kind": "lock", "id": f"L-{name}", "fact_ref": "planner", "reason": "promised",
        "hardness": "hard", "operation_id": f"{name}:1", "machine_id": "M", "start": start,
    }  # fmt: skip


def _spans(
    *jobs: dict[str, Any], hours: list[tuple[float, float]] | None = None, **request: Any
) -> dict[str, tuple[float, float]]:
    problem = {
        "id": "fixed",
        "jobs": list(jobs),
        "machines": [machine("M", calendar_id="C" if hours else None)],
        "work_centers": [{"id": "WC"}],
        "calendars": [{"id": "C", "intervals": hours}] if hours else [],
    }
    result = solve(request_from(problem, **request), solver=registry.get(NAME))
    assert result.verified, result.issues
    return {a.operation_id[0]: (a.start, a.end) for a in result.schedule.assignments}


WIDE = {"earliest_start": 0.0, "latest_start": 500.0}


def test_a_locked_step_gets_its_place_before_a_step_with_a_wide_window() -> None:
    # W may start from 0 to 500. At 0 it would take the place of A, which must start at 3.
    spans = _spans(_job("W", 5, pin=WIDE), _job("A", 5), overrides=[_lock("A", 3)])
    assert spans == {"A": (3, 8), "W": (8, 13)}


def test_a_frozen_step_gets_its_place_before_a_step_with_a_wide_window() -> None:
    previous = {
        "plan_id": "morning",
        "problem_digest": "d",
        "assignments": [{"operation_id": "A:1", "machine_id": "M", "start": 3.0}],
    }
    spans = _spans(
        _job("W", 5, pin=WIDE),
        _job("A", 5),
        profile={"frozen_zone": {"until": 50.0, "tolerance": 0.0}},
        previous_plan=previous,
    )
    assert spans == {"A": (3, 8), "W": (8, 13)}


def test_no_work_is_planned_across_a_locked_step_without_work() -> None:
    # B (5 s, due 12) would run 7 to 12, across Z at 10. It ends at 10 instead.
    spans = _spans(_job("B", 5, 12), _job("Z", 0), overrides=[_lock("Z", 10)])
    assert spans == {"B": (5, 10), "Z": (10, 10)}


def test_work_that_pauses_does_not_cross_a_locked_step_at_the_opening() -> None:
    # B (4 s, due 12) would run 3 to 5 and 10 to 12, across Z at the opening. It runs 1 to 5.
    spans = _spans(
        _job("B", 4, 12, shift_crossing="pause"),
        _job("Z", 0),
        hours=[(0, 5), (10, 15)],
        overrides=[_lock("Z", 10)],
    )
    assert spans == {"B": (1, 5), "Z": (10, 10)}


def test_the_work_before_a_locked_step_is_placed_before_other_forward_jobs() -> None:
    # Neither job has a due date, and A is first by id. B:2 is locked at 10, so B:1 (5 s) must
    # be done by then: it runs first, and A (8 s) after it.
    second = op("B:2", {"M2": 5}, predecessors=[{"operation_id": "B:1"}])
    problem = {
        "id": "fixed",
        "jobs": [_job("A", 8), {"id": "B", "operations": [op("B:1", {"M": 5}), second]}],
        "machines": [machine("M"), machine("M2")],
        "work_centers": [{"id": "WC"}],
    }
    lock = _lock("B", 10) | {"operation_id": "B:2", "machine_id": "M2"}
    result = solve(request_from(problem, overrides=[lock]), solver=registry.get(NAME))
    assert result.verified, result.issues
    starts = {a.operation_id: a.start for a in result.schedule.assignments}
    assert starts == {"B:1": 0, "B:2": 10, "A:1": 5}
