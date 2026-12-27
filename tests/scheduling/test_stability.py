"""Share of the previous plan that moved (`twinflow.scheduling.stability`).

Shop: ops A-1, B-1, C-1, D-1 of 10 s each, one per machine order below. The previous plan put
them on M1 at 0, 10, 20 and 30. "Moved" is `ObjectiveKind.CHURN`; every case checks that too.
"""

from __future__ import annotations

from typing import Any

import pytest
from kernel_cases import compile_request, machine, op, request_from

from twinflow.scheduling.model import (
    Assignment,
    FrozenZone,
    ObjectiveKind,
    PreviousAssignment,
    PreviousPlan,
    Schedule,
    SolveRequest,
)
from twinflow.scheduling.objectives import evaluate
from twinflow.scheduling.stability import churn_percent


def _request(
    status: dict[str, dict[str, Any]] | None = None, **request_fields: Any
) -> SolveRequest:
    jobs = [
        {
            "id": name,
            "operations": [op(f"{name}-1", {"M1": 10.0, "M2": 10.0})],
            **(status or {}).get(name, {}),
        }
        for name in "ABCD"
    ]
    problem = {
        "id": "stability",
        "jobs": jobs,
        "machines": [machine("M1"), machine("M2")],
        "work_centers": [{"id": "WC"}],
    }
    return request_from(problem, **request_fields)


def _previous(**starts: float) -> PreviousPlan:
    return PreviousPlan(
        plan_id="previous",
        problem_digest="digest",
        assignments=tuple(
            PreviousAssignment(operation_id=f"{name}-1", machine_id="M1", start=start)
            for name, start in starts.items()
        ),
    )


def _schedule(**places: tuple[str, float]) -> Schedule:
    return Schedule(
        status="FEASIBLE",
        solver="by_hand",
        elapsed_seconds=0.0,
        assignments=tuple(
            Assignment(
                operation_id=f"{name}-1", machine_id=m, start=start, setup_end=start, end=start + 10
            )
            for name, (m, start) in places.items()
        ),
    )


PREVIOUS = _previous(A=0, B=10, C=20, D=30)


def test_one_op_later_and_one_on_another_machine_is_half_of_four() -> None:
    schedule = _schedule(A=("M1", 0), B=("M2", 10), C=("M1", 25), D=("M1", 35))
    # B changed machine, C and D start 5 s later
    assert churn_percent(_request(), PREVIOUS, schedule, 0.0) == 75.0
    # 5 s is not more than a 5 s tolerance; the machine change still counts
    assert churn_percent(_request(), PREVIOUS, schedule, 5.0) == 25.0


def test_the_moved_count_is_the_churn_objective() -> None:
    schedule = _schedule(A=("M1", 0), B=("M2", 10), C=("M1", 25), D=("M1", 35))
    request = _request(profile={"frozen_zone": FrozenZone(until=0, tolerance=5).model_dump()})
    churn = evaluate(compile_request(request), schedule, PREVIOUS)[ObjectiveKind.CHURN]
    assert churn == 1.0
    assert churn_percent(request, PREVIOUS, schedule, 5.0) == 100.0 * churn / 4


def test_an_unchanged_plan_is_zero_percent() -> None:
    schedule = _schedule(A=("M1", 0), B=("M1", 10), C=("M1", 20), D=("M1", 30))
    assert churn_percent(_request(), PREVIOUS, schedule, 0.0) == 0.0


def test_an_empty_previous_plan_is_zero_percent() -> None:
    schedule = _schedule(A=("M1", 0), B=("M1", 10), C=("M1", 20), D=("M1", 30))
    assert churn_percent(_request(), _previous(), schedule, 0.0) == 0.0


def test_finished_held_and_vanished_ops_are_not_open() -> None:
    done_op = [op("A-1", {"M1": 10.0}, status={"state": "done"})]
    request = _request({"A": {"operations": done_op}, "B": {"status": "held"}})
    previous = _previous(A=0, B=10, C=20, D=30, GONE=40)
    schedule = _schedule(C=("M1", 20), D=("M1", 31))
    # open: C and D; moved: D
    assert churn_percent(request, previous, schedule, 0.0) == 50.0


def test_a_hold_override_in_the_request_closes_the_job() -> None:
    hold = {
        "kind": "hold",
        "id": "H",
        "fact_ref": "test",
        "reason": "waiting for the customer",
        "hardness": "hard",
        "job_id": "A",
    }
    request = _request(overrides=[hold])
    schedule = _schedule(B=("M1", 0), C=("M1", 20), D=("M1", 30))
    expected = pytest.approx(100.0 / 3)
    assert churn_percent(request, PREVIOUS, schedule, 0.0) == expected
    assert churn_percent(compile_request(request), PREVIOUS, schedule, 0.0) == expected


def test_a_plain_problem_is_enough() -> None:
    schedule = _schedule(A=("M1", 1), B=("M1", 11), C=("M1", 21), D=("M1", 31))
    assert churn_percent(_request().problem, PREVIOUS, schedule, 0.0) == 100.0


def test_new_ops_do_not_change_the_share() -> None:
    schedule = _schedule(A=("M1", 0), B=("M1", 12), C=("M2", 0), D=("M2", 10))
    assert churn_percent(_request(), _previous(A=0, B=10), schedule, 0.0) == 50.0
