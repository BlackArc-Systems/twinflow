"""Plans are stored with rounded times: a rounding error is not a move and breaks no pin."""

from __future__ import annotations

from typing import Any

import pytest

from twinflow.scheduling import registry
from twinflow.scheduling.kernel.decode import Decoded, decode
from twinflow.scheduling.kernel.index import ProblemIndex
from twinflow.scheduling.kernel.score import fast_values
from twinflow.scheduling.model import ObjectiveKind, SolveRequest
from twinflow.scheduling.overrides import apply_overrides
from twinflow.scheduling.solver import solve
from twinflow.scheduling.stability import churn_percent

SEVENTH = 3600.0 / 7.0  # 514.285714285..., stored as 514.285714


def _request(second_start: float, *, frozen: bool = False, tolerance: float = 0.0) -> SolveRequest:
    """A then B on one machine, a seventh of an hour each; B starts when A ends."""
    option = {
        "machine_id": "M", "fixed_seconds": SEVENTH, "unit_seconds": 0.0, "preference_cost": 0.0,
    }  # fmt: skip
    jobs: list[dict[str, Any]] = [
        {
            "id": f"J{name}",
            "due": due,
            "operations": [
                {"id": name, "work_center_id": "WC", "quantity": 1, "options": [option]}
            ],
        }
        for name, due in (("A", 1000.0), ("B", 2000.0))
    ]
    return SolveRequest.model_validate(
        {
            "schema_version": "2.0",
            "problem": {
                "id": "P",
                "jobs": jobs,
                "machines": [{"id": "M", "work_center_id": "WC"}],
                "work_centers": [{"id": "WC"}],
            },
            "profile": {
                "frozen_zone": {"until": 5000.0 if frozen else 0.0, "tolerance": tolerance}
            },
            "previous_plan": {
                "plan_id": "stored",
                "problem_digest": "d",
                "assignments": [
                    {"operation_id": "A", "machine_id": "M", "start": 0.0},
                    {"operation_id": "B", "machine_id": "M", "start": second_start},
                ],
            },
        }
    )


@pytest.mark.parametrize(
    ("stored", "tolerance", "moved"),
    [
        (round(SEVENTH, 6), 0.0, 0.0),
        (SEVENTH - 1e-3, 0.0, 1.0),
        (round(SEVENTH, 6) - 60.0, 60.0, 0.0),
        (SEVENTH - 60.001, 60.0, 1.0),
    ],
)
def test_a_rounding_error_does_not_count_as_moved(
    stored: float, tolerance: float, moved: float
) -> None:
    request = _request(stored, tolerance=tolerance)
    result = solve(request, solver=registry.get("edd"))
    assert result.verified
    assert result.objective_values[ObjectiveKind.CHURN] == moved
    previous = request.previous_plan
    assert previous is not None
    assert churn_percent(request, previous, result.schedule, tolerance) == 50.0 * moved
    index = ProblemIndex.build(apply_overrides(request).problem)
    decoded = decode(index, {"A": "M", "B": "M"}, {"M": ("A", "B")})
    assert isinstance(decoded, Decoded)
    assert fast_values(index, decoded, previous, tolerance)[ObjectiveKind.CHURN] == moved


@pytest.mark.parametrize("solver", ["baseline", "edd", "gt_active", "reschedule", "tabu"])
@pytest.mark.parametrize("tolerance", [0.0, 60.0])
def test_a_frozen_plan_stored_with_rounded_times_can_be_planned_again(
    solver: str, tolerance: float
) -> None:
    # B may start at most `tolerance` after its stored start, and A ends a hair after that.
    request = _request(round(SEVENTH, 6) - tolerance, frozen=True, tolerance=tolerance)
    result = solve(request, solver=registry.get(solver), budget_seconds=1.0)
    assert result.issues == ()
    assert result.verified
    assert [a.operation_id for a in result.schedule.assignments] == ["A", "B"]


@pytest.mark.parametrize("solver", ["baseline", "edd"])
def test_more_than_a_rounding_error_still_breaks_the_pin(solver: str) -> None:
    result = solve(_request(SEVENTH - 1e-3, frozen=True), solver=registry.get(solver))
    assert not result.verified


@pytest.mark.parametrize("solver", ["baseline", "edd", "gt_active", "reschedule"])
def test_the_error_does_not_grow_along_a_frozen_chain(solver: str) -> None:
    # Each step ends a hair after the next one's stored start; planning again and storing again
    # must not push the later steps further away every time.
    exact = [0.0, SEVENTH, 2 * SEVENTH]
    stored = [round(start, 6) for start in exact]
    for _ in range(3):
        result = solve(_chain(stored), solver=registry.get(solver))
        assert result.verified, result.issues
        starts = [a.start for a in sorted(result.schedule.assignments, key=lambda a: a.start)]
        assert starts == pytest.approx(exact, abs=1e-6)
        assert result.objective_values[ObjectiveKind.CHURN] == 0.0
        stored = [round(start, 6) for start in starts]
    assert stored == [round(start, 6) for start in exact]


def _chain(starts: list[float]) -> SolveRequest:
    """Steps S0 -> S1 -> S2 of one order, each on its own machine, all frozen at `starts`."""
    data = _request(0.0, frozen=True).model_dump(mode="json")
    template = data["problem"]["jobs"][0]["operations"][0]
    steps = []
    for n in range(len(starts)):
        option = {**template["options"][0], "machine_id": f"M{n}"}
        links = [{"operation_id": f"S{n - 1}"}] if n else []
        steps.append({**template, "id": f"S{n}", "options": [option], "predecessors": links})
    data["problem"]["jobs"] = [{"id": "J", "operations": steps}]
    data["problem"]["machines"] = [
        {"id": f"M{n}", "work_center_id": "WC"} for n in range(len(starts))
    ]
    data["previous_plan"]["assignments"] = [
        {"operation_id": f"S{n}", "machine_id": f"M{n}", "start": start}
        for n, start in enumerate(starts)
    ]
    return SolveRequest.model_validate(data)
