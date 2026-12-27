"""`tie_break` param of the dispatch solvers: what decides between equal priorities.

`op_id` (default), `due` (earliest), `release` (earliest), `weight` (largest); op id always
settles what remains. Hand case, one machine, spt, every run 5 s, all ready at 100:

    A: due 30, release 2, weight class 1    op_id   A B C D
    B: due 20, release 3, weight class 4    due     B C A D  (B, C tie at 20; D has no due)
    C: due 20, release 1, weight class 2    release D C A B
    D: no due, release 0, weight class 2    weight  B C D A  (C, D tie)
"""

from __future__ import annotations

from typing import Any

import pytest
from kernel_cases import machine, op, request_from

from twinflow.scheduling import registry
from twinflow.scheduling.model import SolveResult
from twinflow.scheduling.solver import solve

JOBS: dict[str, dict[str, Any]] = {
    "A": {"due": 30.0, "release": 2.0, "weight_class": 1},
    "B": {"due": 20.0, "release": 3.0, "weight_class": 4},
    "C": {"due": 20.0, "release": 1.0, "weight_class": 2},
    "D": {"due": None, "release": 0.0, "weight_class": 2},
}
ORDERS = {"op_id": "ABCD", "due": "BCAD", "release": "DCAB", "weight": "BCDA"}


def _run(name: str, params: dict[str, Any], **job: Any) -> SolveResult:
    jobs = [
        {"id": f"J{o}", "operations": [op(o, {"M": 5.0})]} | fields | job
        for o, fields in JOBS.items()
    ]
    problem = {
        "id": "ties",
        "jobs": jobs,
        "machines": [machine("M", state={"available_from": 100.0})],
        "work_centers": [{"id": "WC"}],
    }
    request = request_from(problem, profile={"method_params": {name: params}})
    return solve(request, solver=registry.get(name))


def _order(result: SolveResult) -> str:
    assert result.verified, result.issues
    return "".join(
        a.operation_id for a in sorted(result.schedule.assignments, key=lambda a: a.start)
    )


@pytest.mark.parametrize(("tie_break", "expected"), ORDERS.items())
def test_tie_break_orders_equal_priorities_by_hand(tie_break: str, expected: str) -> None:
    assert _order(_run("spt", {"tie_break": tie_break})) == expected


def test_default_is_the_operation_id() -> None:
    assert _order(_run("spt", {})) == ORDERS["op_id"]


def test_tie_break_never_overrules_the_rule() -> None:
    # edd: B and C tie at 20 and weight puts B first; A and D keep their places.
    assert _order(_run("edd", {"tie_break": "weight"})) == "BCAD"
    assert _order(_run("edd", {"tie_break": "release"})) == "CBAD"


@pytest.mark.parametrize("name", ["atc", "atcs"])
def test_composite_rules_take_the_param(name: str) -> None:
    # Same due and weight for all: equal indexes, so only the release differs.
    same = {"due": 500.0, "weight_class": 1}
    assert _order(_run(name, {}, **same)) == "ABCD"
    assert _order(_run(name, {"tie_break": "release"}, **same)) == "DCAB"


@pytest.mark.parametrize("name", ["edd", "atcs"])
@pytest.mark.parametrize("value", ["random", 3, True])
def test_unknown_value_is_a_named_issue(name: str, value: Any) -> None:
    result = _run(name, {"tie_break": value})
    assert result.schedule.status == "UNKNOWN"
    (issue,) = result.issues
    assert issue.code == "invalid_method_param"
    assert issue.path == f"profile.method_params.{name}"
    assert issue.message == "tie_break must be one of op_id, due, release, weight"


def test_tie_break_is_not_a_rule_param() -> None:
    with pytest.raises(ValueError, match="tie_break is a solver param"):
        registry.rule("atcs", tie_break="due")


def test_registry_tells_which_solvers_read_the_param() -> None:
    dispatch = {i.name for i in registry.available() if i.family in ("dispatch", "composite")}
    assert {i.name for i in registry.available() if registry.accepts_tie_break(i.name)} == dispatch
