"""`reschedule` params `max_degradation` and `warm_rule` (COMP-020).

One machine, hand-worked plans. The improver is replaced by one that finds nothing, so
`reschedule` returns its warm start and the plan shows what the param did.
"""

from __future__ import annotations

from typing import Any

import pytest
from kernel_cases import machine, op, request_from

from twinflow.scheduling import registry
from twinflow.scheduling.model import Schedule, SolveResult
from twinflow.scheduling.solver import solve

WT_SUM = {"mode": "weighted_sum", "terms": [{"kind": "weighted_tardiness", "weight": 1.0}]}


class _FindsNothing:
    name = "tabu"
    capabilities: frozenset[Any] = frozenset()

    def solve(self, problem: Any, **_: Any) -> Schedule:
        return Schedule(status="UNKNOWN", assignments=(), solver="tabu", elapsed_seconds=0.0)


def _reschedule(
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[dict[str, Any]],
    previous: list[tuple[str, str, float]],
    **params: Any,
) -> SolveResult:
    request = request_from(
        {
            "id": "params",
            "jobs": jobs,
            "machines": [machine("M1")],
            "work_centers": [{"id": "WC"}],
        },
        profile={"objective": WT_SUM, "method_params": {"reschedule": params}},
        previous_plan={
            "plan_id": "previous",
            "problem_digest": "digest",
            "assignments": [
                {"operation_id": o, "machine_id": m, "start": start} for o, m, start in previous
            ],
        },
    )
    solver = registry.get("reschedule")
    monkeypatch.setattr(registry, "get", lambda name, **_: _FindsNothing())
    return solve(request, solver=solver, budget_seconds=10.0)


def _order(result: SolveResult) -> list[str]:
    assert result.verified, result.issues
    return [a.operation_id for a in sorted(result.schedule.assignments, key=lambda a: a.start)]


def _job(job_id: str, run: float, due: float, weight: float) -> dict[str, Any]:
    operations = [op(f"{job_id}-1", {"M1": run})]
    return {"id": job_id, "due": due, "weight_override": weight, "operations": operations}


# A and B were planned at 0 and 10; the urgent C is new. C first costs 4 x 5 = 20 weighted
# seconds late and moves both; A, B, C costs 4 x 25 = 100 (4 times worse) and moves none.
RUSH_JOBS = [_job("A", 10, 100, 1), _job("B", 10, 100, 1), _job("C", 10, 5, 4)]
RUSH_PREVIOUS = [("A-1", "M1", 0.0), ("B-1", "M1", 10.0)]


def test_max_degradation_decides_how_much_worse_a_kept_plan_may_be(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = _reschedule(monkeypatch, RUSH_JOBS, RUSH_PREVIOUS, max_degradation=10)
    assert _order(kept) == ["A-1", "B-1", "C-1"]


@pytest.mark.parametrize("params", [{}, {"max_degradation": 0.05}, {"max_degradation": 0}])
def test_the_default_max_degradation_is_5_percent(
    monkeypatch: pytest.MonkeyPatch, params: dict[str, Any]
) -> None:
    assert _order(_reschedule(monkeypatch, RUSH_JOBS, RUSH_PREVIOUS, **params))[0] == "C-1"


# Both ops ran on a machine that is gone, so the warm rule orders them freely: `edd` takes
# the earlier due date A, `atcs` the short heavy B.
MOVED_JOBS = [_job("A", 100, 10, 1), _job("B", 1, 20, 100)]
MOVED_PREVIOUS = [("A-1", "GONE", 0.0), ("B-1", "GONE", 100.0)]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({}, ["B-1", "A-1"]),
        ({"warm_rule": "atcs"}, ["B-1", "A-1"]),
        ({"warm_rule": "edd"}, ["A-1", "B-1"]),
    ],
)
def test_warm_rule_orders_the_ops_that_must_move(
    monkeypatch: pytest.MonkeyPatch, params: dict[str, Any], expected: list[str]
) -> None:
    assert _order(_reschedule(monkeypatch, MOVED_JOBS, MOVED_PREVIOUS, **params)) == expected


@pytest.mark.parametrize(
    ("params", "code", "named"),
    [
        ({"max_degradation": -0.1}, "invalid_method_param", "max_degradation"),
        ({"max_degradation": "much"}, "invalid_method_param", "max_degradation"),
        ({"max_degradation": True}, "invalid_method_param", "max_degradation"),
        ({"warm_rule": 3}, "invalid_method_param", "warm_rule"),
        ({"warm_rule": ""}, "invalid_method_param", "warm_rule"),
        ({"warm_rule": "no_such_rule"}, "subsolver_unavailable", "no_such_rule"),
    ],
)
def test_an_invalid_param_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, params: dict[str, Any], code: str, named: str
) -> None:
    result = _reschedule(monkeypatch, RUSH_JOBS, RUSH_PREVIOUS, **params)
    assert result.schedule.status == "UNKNOWN"
    assert [issue.code for issue in result.issues] == [code]
    assert named in result.issues[0].message


@pytest.mark.parametrize("name", ["reschedule", "rush_insert"])
def test_reactive_solvers_refuse_a_campaign_limit_by_name(name: str) -> None:
    # An insertion or the improver can join two campaigns, so the limit is never run as if absent.
    problem = {
        "id": "campaign",
        "max_family_campaign": 1,
        "jobs": RUSH_JOBS,
        "machines": [machine("M1")],
        "work_centers": [{"id": "WC"}],
    }
    result = solve(request_from(problem), solver=registry.get(name))
    assert [issue.code for issue in result.issues] == ["unsupported_feature"]
    assert "family_campaign" in result.issues[0].message
