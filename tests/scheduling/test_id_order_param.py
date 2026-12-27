"""`id_order` param: how equal priorities read an id. `text` is today, `number` reads digits.

As text "WO-10" is before "WO-9". As a number WO-9 comes first. The id is the last resort of
every tie break, so the setting also decides what `tie_break` leaves equal.
"""

from __future__ import annotations

from typing import Any

import pytest
from kernel_cases import machine, op, request_from

from twinflow import scheduling
from twinflow.scheduling import registry
from twinflow.scheduling.model import SolveResult
from twinflow.scheduling.solver import solve


def _run(name: str, params: dict[str, Any], *ids: str, **job: Any) -> SolveResult:
    """Jobs of 5 s with one step each, alike but for the id."""
    problem = {
        "id": "ties",
        "jobs": [{"id": i, "operations": [op(f"{i}:10", {"M": 5.0})]} | job for i in ids],
        "machines": [machine("M")],
        "work_centers": [{"id": "WC"}],
    }
    request = request_from(problem, profile={"method_params": {name: params}})
    return solve(request, solver=registry.get(name))


def _order(result: SolveResult) -> list[str]:
    assert result.verified, result.issues
    placed = sorted(result.schedule.assignments, key=lambda a: a.start)
    return [a.operation_id.split(":")[0] for a in placed]


NUMBER = {"id_order": "number"}


@pytest.mark.parametrize("name", ["edd", "spt", "fifo", "cr", "atcs"])
def test_number_reads_digits_as_a_number(name: str) -> None:
    due = {"due": 500.0}
    ids = ("WO-100", "WO-9", "WO-10")
    assert _order(_run(name, NUMBER, *ids, **due)) == ["WO-9", "WO-10", "WO-100"]
    # The tie is on the operation id, and as text "WO-100:10" is before "WO-10:10".
    assert _order(_run(name, {}, *ids, **due)) == ["WO-100", "WO-10", "WO-9"]


def test_text_out_loud_is_the_default() -> None:
    ids = ("WO-9", "WO-10")
    text = _order(_run("spt", {"id_order": "text"}, *ids))
    assert text == _order(_run("spt", {}, *ids)) == ["WO-10", "WO-9"]
    assert _order(_run("spt", NUMBER, *ids)) != text


def test_each_group_of_digits_is_read_on_its_own() -> None:
    # Line 2 before line 10 of the same order, and order 9 before order 10.
    ids = ("WO-10-1", "WO-9-10", "WO-9-2")
    assert _order(_run("spt", NUMBER, *ids)) == ["WO-9-2", "WO-9-10", "WO-10-1"]


def test_ids_that_are_equal_as_numbers_go_by_text() -> None:
    # 9 = 09, so the text decides and the answer never depends on the input order.
    for ids in (("WO-9", "WO-10", "WO-09"), ("WO-09", "WO-10", "WO-9")):
        assert _order(_run("spt", NUMBER, *ids)) == ["WO-09", "WO-9", "WO-10"]


def test_ids_that_start_with_a_digit_or_a_letter_can_be_compared() -> None:
    # Digits come before letters, as in text.
    assert _order(_run("spt", NUMBER, "10", "A-2", "9")) == ["9", "10", "A-2"]


def test_it_never_overrules_the_tie_break() -> None:
    params = {"tie_break": "weight", **NUMBER}
    problem = {
        "id": "ties",
        "jobs": [
            {"id": i, "weight_class": w, "operations": [op(f"{i}:10", {"M": 5.0})]}
            for i, w in (("WO-9", 1), ("WO-10", 1), ("WO-100", 4))
        ],
        "machines": [machine("M")],
        "work_centers": [{"id": "WC"}],
    }
    request = request_from(problem, profile={"method_params": {"spt": params}})
    assert _order(solve(request, solver=registry.get("spt"))) == ["WO-100", "WO-9", "WO-10"]


@pytest.mark.parametrize("value", ["roman", 3, True])
def test_an_unknown_value_is_a_named_issue(value: Any) -> None:
    result = _run("edd", {"id_order": value}, "WO-9")
    assert result.schedule.status == "UNKNOWN"
    (issue,) = result.issues
    assert (issue.code, issue.path) == ("invalid_method_param", "profile.method_params.edd")
    assert issue.message == "id_order must be one of text, number"


def test_the_registry_tells_which_solvers_read_it() -> None:
    reads = {i.name for i in registry.available() if scheduling.solver_accepts_id_order(i.name)}
    ties = {i.name for i in registry.available() if registry.accepts_tie_break(i.name)}
    assert reads == ties | {"latest_finish"}
