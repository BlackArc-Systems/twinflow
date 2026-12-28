"""`Job.released_at`: when an order was released, which may be before `now`. Only `fifo` reads it.

`Job.release` stays the earliest start. Without `released_at`, `fifo` reads `release` as before.
"""

from __future__ import annotations

from typing import Any

from kernel_cases import machine, op, request_from

from twinflow.scheduling import registry
from twinflow.scheduling.model import SolveRequest
from twinflow.scheduling.solver import solve


def _request(**released: dict[str, Any]) -> SolveRequest:
    problem = {
        "id": "fifo",
        "jobs": [
            {"id": name, "operations": [op(f"{name}:1", {"M": 5.0})]} | fields
            for name, fields in released.items()
        ],
        "machines": [machine("M", state={"available_from": 100.0})],
        "work_centers": [{"id": "WC"}],
    }
    return request_from(problem)


def _order(rule: str, **released: dict[str, Any]) -> str:
    result = solve(_request(**released), solver=registry.get(rule))
    assert result.verified, result.issues
    placed = sorted(result.schedule.assignments, key=lambda a: a.start)
    return "".join(a.operation_id[0] for a in placed)


def test_fifo_runs_the_oldest_release_first() -> None:
    old = {"A": {"released_at": -100.0}, "B": {"released_at": -300.0}, "C": {"released_at": -200.0}}
    assert _order("fifo", **old) == "BCA"


def test_a_job_without_it_is_read_by_its_release() -> None:
    # A counts as released at 0, after B at -1 and before C at 50.
    jobs = {"A": {}, "B": {"released_at": -1.0}, "C": {"release": 50.0}}
    assert _order("fifo", **jobs) == "BAC"


def test_other_rules_do_not_read_it() -> None:
    jobs = {"A": {"released_at": -100.0}, "B": {"released_at": -300.0}}
    assert _order("spt", **jobs) == "AB"


def test_it_never_moves_the_earliest_start() -> None:
    result = solve(
        _request(A={"release": 150.0, "released_at": -10.0}), solver=registry.get("fifo")
    )
    (placed,) = result.schedule.assignments
    assert result.verified and placed.start == 150.0


def test_it_is_in_a_dump_only_when_it_is_set() -> None:
    # Problem digests stored before the field existed must still match.
    plain, dated = _request(A={}, B={"released_at": -5.0}).problem.jobs
    assert "released_at" not in plain.model_dump(mode="json")
    assert dated.model_dump(mode="json")["released_at"] == -5.0
