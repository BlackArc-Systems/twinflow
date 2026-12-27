"""A frozen pin that cannot hold is released, and the verifier finds each reason itself.

The shop: jobs J (operations J-1 then J-2) and K (K-1). J-1 and K-1 may run on M1 or M2,
J-2 on M3 or M4. Every operation takes 10 s. The previous plan ran J-1 on M1 at 20, J-2 on M3
at 40 and K-1 on M2 at 20; everything before 100 is frozen, give or take 5 s.
"""

from __future__ import annotations

from typing import Any

import pytest

from twinflow.scheduling import registry
from twinflow.scheduling.model import (
    Assignment,
    CompiledProblem,
    PreviousPlan,
    Schedule,
    SolveRequest,
)
from twinflow.scheduling.overrides import apply_overrides
from twinflow.scheduling.solver import solve
from twinflow.scheduling.verifier import verify

ALL = {"J-1", "J-2", "K-1"}
OPEN = [[0.0, 1000.0]]


def _op(op_id: str, center: str, machines: list[str], **fields: Any) -> dict[str, Any]:
    options = [
        {"machine_id": m, "fixed_seconds": 10.0, "unit_seconds": 0.0, "preference_cost": 0.0}
        for m in machines
    ]
    return {"id": op_id, "work_center_id": center, "quantity": 1, "options": options, **fields}


def _request(
    *,
    now: float = 0.0,
    j1: dict[str, Any] | None = None,
    j1_machines: tuple[str, ...] = ("M1", "M2"),
    m1_available: float = 0.0,
    m1_hours: list[list[float]] | None = None,
    crew_hours: list[list[float]] | None = None,
    overrides: list[dict[str, Any]] | None = None,
) -> SolveRequest:
    first = _op("J-1", "A", list(j1_machines), **(j1 or {}))
    if crew_hours is not None:
        first["operator_needs"] = [{"pool_id": "CREW", "quantity": 1, "phase": "both"}]
    second = _op("J-2", "B", ["M3", "M4"], predecessors=[{"operation_id": "J-1"}])
    centers = {"M1": "A", "M2": "A", "M3": "B", "M4": "B"}
    machines: list[dict[str, Any]] = [
        {"id": m, "work_center_id": center} for m, center in centers.items()
    ]
    machines[0]["calendar_id"] = "M1-HOURS"
    machines[0]["state"] = {"available_from": m1_available}
    return SolveRequest.model_validate(
        {
            "schema_version": "2.0",
            "problem": {
                "id": "P",
                "now": now,
                "work_centers": [{"id": "A"}, {"id": "B"}],
                "machines": machines,
                "calendars": [
                    {"id": "M1-HOURS", "intervals": m1_hours or OPEN},
                    {"id": "CREW-HOURS", "intervals": crew_hours or OPEN},
                ],
                "operator_pools": [{"id": "CREW", "size": 1, "calendar_id": "CREW-HOURS"}],
                "jobs": [
                    {"id": "J", "operations": [first, second]},
                    {"id": "K", "operations": [_op("K-1", "A", ["M1", "M2"])]},
                ],
            },
            "profile": {"frozen_zone": {"until": 100.0, "tolerance": 5.0}},
            "overrides": overrides or [],
            "previous_plan": {
                "plan_id": "before",
                "problem_digest": "d",
                "assignments": [
                    {"operation_id": "J-1", "machine_id": "M1", "start": 20.0},
                    {"operation_id": "J-2", "machine_id": "M3", "start": 40.0},
                    {"operation_id": "K-1", "machine_id": "M2", "start": 20.0},
                ],
            },
        }
    )


CASES: dict[str, tuple[SolveRequest, set[str]]] = {
    "machine is no longer an option": (_request(j1_machines=("M2",)), {"J-1", "J-2"}),
    "machine has no hours in the window": (
        _request(m1_hours=[[0.0, 15.0], [26.0, 1000.0]]),
        {"J-1", "J-2"},
    ),
    "crew has no hours in the window": (
        _request(crew_hours=[[0.0, 10.0], [50.0, 1000.0]]),
        {"J-1", "J-2"},
    ),
    "hours end before the window": (_request(m1_hours=[[0.0, 12.0]]), {"J-1", "J-2"}),
    "machine is down past the window": (_request(m1_available=25.001), {"J-1", "J-2"}),
    "machine comes back outside its hours": (
        _request(m1_available=22.0, m1_hours=[[0.0, 21.0], [40.0, 1000.0]]),
        {"J-1", "J-2"},
    ),
    "every window is over": (_request(now=50.0), ALL),
    "the first two windows are over": (_request(now=30.0), ALL),
}
HOLDS: dict[str, SolveRequest] = {
    "nothing changed": _request(),
    "the window ends now": _request(now=25.0),
    "machine is back just inside the window": _request(m1_available=25.0),
    "part of the window is worked": _request(m1_hours=[[0.0, 15.0], [24.0, 1000.0]]),
    "the step is already running": _request(
        now=30.0,
        j1={"status": {"state": "in_progress", "machine_id": "M1", "remaining_seconds": 5.0}},
    ),
}


def _pinned(compiled: CompiledProblem) -> set[str]:
    ops = [op for job in compiled.problem.jobs for op in job.operations]
    return {op.id for op in ops if op.pin is not None}


@pytest.mark.parametrize("name", CASES)
def test_a_pin_that_cannot_hold_is_released_and_listed(name: str) -> None:
    request, released = CASES[name]
    compiled = apply_overrides(request)
    assert set(compiled.released_from_frozen) == released
    assert _pinned(compiled) == ALL - released


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("solver", ["baseline", "edd", "reschedule"])
def test_released_work_gets_a_verified_plan(name: str, solver: str) -> None:
    result = solve(CASES[name][0], solver=registry.get(solver), budget_seconds=1.0)
    assert result.issues == ()
    assert result.verified


@pytest.mark.parametrize("name", HOLDS)
def test_everything_else_stays_frozen(name: str) -> None:
    compiled = apply_overrides(HOLDS[name])
    expected = {"J-2"} if name == "the step is already running" else {"J-1", "J-2"}
    assert expected <= _pinned(compiled)
    assert expected.isdisjoint(compiled.released_from_frozen)


def test_a_release_reaches_through_a_step_that_was_not_frozen() -> None:
    # J-1 lost its machine. J-2 is not in the old plan, J-3 is: it still waits for J-1.
    data = _request(j1_machines=("M2",)).model_dump(mode="json")
    third = _op("J-3", "B", ["M3", "M4"], predecessors=[{"operation_id": "J-2"}])
    data["problem"]["jobs"][0]["operations"].append(third)
    data["previous_plan"]["assignments"][1]["operation_id"] = "J-3"
    compiled = apply_overrides(SolveRequest.model_validate(data))
    assert compiled.released_from_frozen == ("J-1", "J-3")


# --- the verifier's own answer --------------------------------------------------------------


def _checked(request: SolveRequest, *rows: tuple[str, str, float]) -> list[tuple[str, str]]:
    """Issues of a schedule with these starts, on a compiled problem that lost its pins and
    claims nothing was released: only the verifier's own reading of the request can tell."""
    compiled = apply_overrides(request)
    jobs = tuple(
        job.model_copy(
            update={
                "operations": tuple(op.model_copy(update={"pin": None}) for op in job.operations)
            }
        )
        for job in compiled.problem.jobs
    )
    problem = compiled.problem.model_copy(update={"jobs": jobs})
    silent = compiled.model_copy(update={"problem": problem, "released_from_frozen": ()})
    assignments = tuple(
        Assignment(operation_id=op, machine_id=m, start=start, setup_end=start, end=start + 10.0)
        for op, m, start in rows
    )
    schedule = Schedule(
        status="FEASIBLE", assignments=assignments, solver="hand", elapsed_seconds=0.0
    )
    previous = request.previous_plan
    assert isinstance(previous, PreviousPlan)
    result = verify(silent, request.overrides, schedule, previous)
    return [(issue.code, issue.path) for issue in result.issues]


MOVED = (("J-1", "M2", 60.0), ("J-2", "M4", 80.0))


@pytest.mark.parametrize(
    "name",
    [
        "machine is no longer an option",
        "machine has no hours in the window",
        "crew has no hours in the window",
        "hours end before the window",
        "machine is down past the window",
        "machine comes back outside its hours",
    ],
)
def test_the_verifier_accepts_a_move_with_a_reason(name: str) -> None:
    assert _checked(CASES[name][0], *MOVED, ("K-1", "M2", 20.0)) == []


def test_the_verifier_accepts_a_move_after_the_window() -> None:
    assert _checked(CASES["every window is over"][0], *MOVED, ("K-1", "M1", 60.0)) == []


@pytest.mark.parametrize(
    "name",
    [
        "nothing changed",
        "machine is back just inside the window",
        "part of the window is worked",
    ],
)
def test_the_verifier_reports_a_move_without_a_reason(name: str) -> None:
    found = _checked(HOLDS[name], *MOVED, ("K-1", "M2", 20.0))
    assert found == [("frozen", "J-1"), ("frozen", "J-2")]


def test_the_verifier_reports_work_beside_the_released_route() -> None:
    request, _ = CASES["machine is no longer an option"]
    assert _checked(request, *MOVED, ("K-1", "M1", 20.0)) == [("frozen", "K-1")]


def test_a_forged_release_does_not_pass_the_verifier() -> None:
    request = _request()
    forged = apply_overrides(request).model_copy(update={"released_from_frozen": tuple(ALL)})
    rows = (*MOVED, ("K-1", "M2", 20.0))
    schedule = Schedule(
        status="FEASIBLE",
        assignments=tuple(
            Assignment(operation_id=o, machine_id=m, start=s, setup_end=s, end=s + 10.0)
            for o, m, s in rows
        ),
        solver="hand",
        elapsed_seconds=0.0,
    )
    issues = verify(forged, (), schedule, request.previous_plan).issues
    assert {"J-1", "J-2"} == {issue.path for issue in issues if issue.code == "frozen"}


def test_a_lock_frees_its_own_step_only() -> None:
    lock = {
        "id": "keep", "kind": "lock", "hardness": "hard", "operation_id": "J-1", "start": 10.0,
        "machine_id": "M1", "reason": "customer call", "fact_ref": "erp:order/42",
    }  # fmt: skip
    request = _request(overrides=[lock])
    compiled = apply_overrides(request)
    assert compiled.released_from_frozen == ("J-1",)
    assert _pinned(compiled) == ALL  # J-1 by its lock, the others by the zone
    rows = (("J-1", "M1", 10.0), ("J-2", "M4", 80.0), ("K-1", "M2", 20.0))
    assert _checked(request, *rows) == [("frozen", "J-2")]
