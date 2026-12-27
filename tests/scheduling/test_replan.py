"""`portfolio.api.replan`: re-plan from a previous plan with a chosen method (COMP-029).

`resolve_with_overrides` is `replan` with its defaults; test_planning_api.py pins that one.
"""

from __future__ import annotations

from typing import Any

import pytest
from kernel_cases import machine, op, request_from

from twinflow.scheduling.model import (
    LockOverride,
    PortfolioResult,
    PreviousAssignment,
    PreviousPlan,
    SolveRequest,
)
from twinflow.scheduling.portfolio import api

WT_SUM = {"mode": "weighted_sum", "terms": [{"kind": "weighted_tardiness", "weight": 1.0}]}
PREVIOUS = PreviousPlan(
    plan_id="previous",
    problem_digest="digest",
    assignments=(
        PreviousAssignment(operation_id="A-1", machine_id="M1", start=0.0),
        PreviousAssignment(operation_id="B-1", machine_id="M1", start=10.0),
    ),
)
LOCK = LockOverride(
    id="LOCK",
    fact_ref="test",
    reason="operator pinned it",
    hardness="hard",
    operation_id="B-1",
    start=50.0,
)


def _request() -> SolveRequest:
    jobs = [
        {"id": name, "due": 15.0, "operations": [op(f"{name}-1", {"M1": 10.0})]} for name in "AB"
    ]
    problem = {
        "id": "replan",
        "jobs": jobs,
        "machines": [machine("M1")],
        "work_centers": [{"id": "WC"}],
    }
    return request_from(problem, profile={"objective": WT_SUM, "default_portfolio": ["edd"]})


def _pipelines(result: PortfolioResult) -> list[str]:
    return [c.id for c in result.candidates if not c.id.startswith("pareto:")]


def test_replan_runs_reschedule_then_the_profile_portfolio_by_default() -> None:
    result = api.replan(_request(), PREVIOUS, budget_seconds=2.0)
    assert _pipelines(result) == ["00:reschedule", "01:edd"]
    assert all(c.verified for c in result.candidates)


def test_replan_runs_only_the_given_pipelines() -> None:
    result = api.replan(_request(), PREVIOUS, pipelines=("wspt", "edd"), budget_seconds=2.0)
    assert _pipelines(result) == ["00:wspt", "01:edd"]


def test_replan_applies_the_overrides() -> None:
    result = api.replan(_request(), PREVIOUS, (LOCK,), pipelines=("edd",), budget_seconds=2.0)
    (candidate,) = [c for c in result.candidates if c.pipeline == ("edd",)]
    assert candidate.verified, candidate.issues
    assert {a.operation_id: a.start for a in candidate.schedule.assignments}["B-1"] == 50.0


def test_replan_gives_the_k_lookup_to_atcs() -> None:
    def lookup(*_: Any) -> tuple[float, float]:
        return 3.25, 0.75

    result = api.replan(
        _request(), PREVIOUS, pipelines=("atcs",), k_lookup=lookup, budget_seconds=2.0
    )
    assert result.atcs_runs
    assert {(run.source, run.K1, run.K2) for run in result.atcs_runs} == {("table", 3.25, 0.75)}


def test_resolve_with_overrides_is_replan_with_its_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(api, "replan", lambda *args, **kw: calls.append((args, kw)))
    request = _request()
    api.resolve_with_overrides(request, PREVIOUS, (LOCK,), budget_seconds=3.0, seed=7)
    assert calls == [((request, PREVIOUS, (LOCK,)), {"budget_seconds": 3.0, "seed": 7})]
