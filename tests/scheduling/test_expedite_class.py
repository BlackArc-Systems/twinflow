"""`SchedulingProfile.expedite_class`: the weight class an expedite override gives.

Hand case, one machine, wspt, weights {1: 1, 2: 2, 4: 4}: X (class 1, 10 s) is expedited, Y
(class 1, 4 s) is not. Class 4: X 4/10 = 0.4 > Y 1/4 = 0.25, X first. Class 2: X 0.2, Y first.
"""

from __future__ import annotations

from typing import Any

import pytest
from kernel_cases import machine, op, request_from
from pydantic import ValidationError

from twinflow.scheduling import registry
from twinflow.scheduling.model import SchedulingProfile, SolveRequest
from twinflow.scheduling.overrides import apply_overrides
from twinflow.scheduling.solver import solve

EXPEDITE = {
    "id": "e", "kind": "expedite", "hardness": "hard", "job_id": "JX", "fact_ref": "f",
    "reason": "r",
}  # fmt: skip


def _request(profile: dict[str, Any]) -> SolveRequest:
    problem = {
        "id": "expedite",
        "jobs": [
            {"id": "JX", "operations": [op("X", {"M": 10.0})]},
            {"id": "JY", "operations": [op("Y", {"M": 4.0})]},
        ],
        "machines": [machine("M")],
        "work_centers": [{"id": "WC"}],
    }
    return request_from(problem, profile=profile, overrides=[EXPEDITE])


def _first(request: SolveRequest) -> str:
    result = solve(request, solver=registry.get("wspt"))
    assert result.verified, result.issues
    return min(result.schedule.assignments, key=lambda a: a.start).operation_id


def test_default_is_class_four() -> None:
    assert SchedulingProfile().expedite_class == 4
    assert apply_overrides(_request({})).problem.jobs[0].weight_class == 4


def test_expedite_class_sets_the_tier_and_changes_the_schedule() -> None:
    request = _request({"expedite_class": 2})
    assert apply_overrides(request).problem.jobs[0].weight_class == 2
    assert apply_overrides(request).problem.jobs[0].weight_override == 2.0
    assert _first(_request({})) == "X"
    assert _first(request) == "Y"


def test_expedite_class_must_be_a_weight_class() -> None:
    with pytest.raises(ValidationError):
        SchedulingProfile.model_validate({"expedite_class": 3})


def test_default_is_left_out_of_a_dump_so_stored_digests_hold() -> None:
    assert "expedite_class" not in SchedulingProfile().model_dump(mode="json")
    assert SchedulingProfile(expedite_class=2).model_dump(mode="json")["expedite_class"] == 2
