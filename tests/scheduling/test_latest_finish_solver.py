"""`latest_finish`: each job as late as its due date, its next step and the machines allow.

The solver runs the rule with time reversed, so the finished sequence still reads in rule order.
A job that would have to start before `now` (or before its release) is taken out and placed
forward from `now`, in the first gap that fits. `Schedule.moved_forward` names it with the start
it needed, or None when the past calendar does not reach that far. Seconds below, one machine.
"""

from __future__ import annotations

from typing import Any

import pytest
from generators import random_request
from kernel_cases import machine, op, request_from

from twinflow.scheduling import registry
from twinflow.scheduling.model import SolveResult
from twinflow.scheduling.seam import Feature
from twinflow.scheduling.solver import solve

NAME = "latest_finish"
PROPERTY_SEEDS = range(120)


def _job(name: str, run: float, due: float | None, **fields: Any) -> dict[str, Any]:
    crossing = fields.pop("shift_crossing", "forbid")
    step = op(f"{name}:1", {"M": run}, shift_crossing=crossing)
    return {"id": name, "due": due, "operations": [step]} | fields


def _run(
    *jobs: dict[str, Any], hours: list[tuple[float, float]] | None = None, **params: Any
) -> SolveResult:
    """`hours` are the open spans of the machine; none means always open."""
    problem = {
        "id": "late-start",
        "jobs": list(jobs),
        "machines": [machine("M", calendar_id="C" if hours else None)],
        "work_centers": [{"id": "WC"}],
        "calendars": [{"id": "C", "intervals": hours}] if hours else [],
    }
    request = request_from(problem, profile={"method_params": {NAME: params}})
    return solve(request, solver=registry.get(NAME))


def _spans(result: SolveResult) -> dict[str, tuple[float, float]]:
    assert result.verified, result.issues
    return {a.operation_id[0]: (a.start, a.end) for a in result.schedule.assignments}


def _moved(result: SolveResult) -> list[tuple[str, float | None]]:
    return [(m.job_id, m.needed_start) for m in result.schedule.moved_forward]


# --- placement ------------------------------------------------------------------------------


def test_a_job_ends_when_it_is_due() -> None:
    assert _spans(_run(_job("A", 3, 20))) == {"A": (17, 20)}


def test_an_earlier_due_job_ends_before_the_later_one_starts() -> None:
    # A runs 17 to 20. B is due at 18, but the machine is A's from 17: 12 to 17.
    result = _run(_job("A", 3, 20), _job("B", 5, 18))
    assert _spans(result) == {"A": (17, 20), "B": (12, 17)}
    assert _moved(result) == []


def test_a_finite_plan_can_leave_the_machine_idle_now() -> None:
    # `backward_load` plans from now; this solver waits.
    assert min(start for start, _ in _spans(_run(_job("A", 2, 50), _job("B", 2, 50))).values()) > 0


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        # Both end at 20 together. spt: B (2) before A (5). lpt: A before B.
        ("spt", {"B": (13, 15), "A": (15, 20)}),
        ("lpt", {"A": (13, 18), "B": (18, 20)}),
    ],
)
def test_the_sequence_reads_in_rule_order(
    rule: str, expected: dict[str, tuple[float, float]]
) -> None:
    assert _spans(_run(_job("A", 5, 20), _job("B", 2, 20), rule=rule)) == expected


def test_the_default_rule_is_edd() -> None:
    # B is due first; reversed, A (due later) sits last.
    jobs = (_job("A", 5, 20), _job("B", 2, 19))
    assert _spans(_run(*jobs)) == _spans(_run(*jobs, rule="edd")) == {"B": (13, 15), "A": (15, 20)}


def test_work_that_may_pause_crosses_a_closed_time() -> None:
    # 4 s due at 12, open 0 to 5 and 10 to 15: 2 s from 10, and 2 s that end at 5.
    result = _run(_job("A", 4, 12, shift_crossing="pause"), hours=[(0, 5), (10, 15)])
    assert _spans(result) == {"A": (3, 12)}


def test_work_that_may_not_pause_fits_in_one_open_span() -> None:
    # Only 2 s are open before 12, so all 4 s go before the closed time: 1 to 5.
    result = _run(_job("A", 4, 12), hours=[(0, 5), (10, 15)])
    assert _spans(result) == {"A": (1, 5)}


# --- jobs that had to start in the past -----------------------------------------------------


def test_a_job_that_had_to_start_before_now_is_moved_and_reported() -> None:
    # 10 s due at 4: it had to start at -6. It runs from now and ends at 10.
    result = _run(_job("A", 10, 4))
    assert _spans(result) == {"A": (0, 10)}
    assert _moved(result) == [("A", -6)]


def test_a_moved_job_takes_the_first_gap_that_holds_it_whole() -> None:
    # A keeps 2 to 5. B (4 s, due 3) had to run -2 to 2. The gap 0 to 2 is too short: 5 to 9.
    result = _run(_job("A", 3, 5), _job("B", 4, 3))
    assert _spans(result) == {"A": (2, 5), "B": (5, 9)}
    assert _moved(result) == [("B", -2)]


def test_a_moved_job_uses_a_gap_that_is_just_long_enough() -> None:
    # A keeps 2 to 5. B (2 s, due 1) had to run -1 to 1. The gap 0 to 2 holds it exactly.
    result = _run(_job("A", 3, 5), _job("B", 2, 1))
    assert _spans(result) == {"A": (2, 5), "B": (0, 2)}
    assert _moved(result) == [("B", -1)]


def test_the_release_is_a_limit_like_now() -> None:
    # 4 s due at 10 needs 6, and the job is released at 8.
    result = _run(_job("A", 4, 10, release=8.0))
    assert _spans(result) == {"A": (8, 12)}
    assert _moved(result) == [("A", 6)]


def test_the_needed_start_counts_only_open_time_in_the_past() -> None:
    # 7 s due at 5: 5 s from 0, and 2 s that end at -5. It then runs 0 to 5 and 10 to 12.
    result = _run(_job("A", 7, 5, shift_crossing="pause"), hours=[(-10, -5), (0, 5), (10, 15)])
    assert _spans(result) == {"A": (0, 12)}
    assert _moved(result) == [("A", -7)]


def test_a_calendar_that_does_not_reach_back_gives_no_needed_start() -> None:
    result = _run(_job("A", 7, 5, shift_crossing="pause"), hours=[(0, 5), (10, 15)])
    assert _spans(result) == {"A": (0, 12)}
    assert _moved(result) == [("A", None)]


def test_a_job_without_a_due_goes_forward_and_is_not_reported() -> None:
    result = _run(_job("A", 3, None), _job("B", 3, 10))
    assert _spans(result) == {"A": (0, 3), "B": (7, 10)}
    assert _moved(result) == []


def test_locked_work_keeps_its_place_and_the_rest_is_late_around_it() -> None:
    # A is due at 20 but locked at 14, so it runs 14 to 17. B (5 s, due 20) needs 5 s that end
    # by 14, since 17 to 20 is too short: 9 to 14.
    lock = {
        "kind": "lock", "id": "L-1", "fact_ref": "planner", "reason": "promised",
        "hardness": "hard", "operation_id": "A:1", "machine_id": "M", "start": 14.0,
    }  # fmt: skip
    problem = {
        "id": "locked",
        "jobs": [_job("A", 3, 20), _job("B", 5, 20)],
        "machines": [machine("M")],
        "work_centers": [{"id": "WC"}],
    }
    result = solve(request_from(problem, overrides=[lock]), solver=registry.get(NAME))
    assert _spans(result) == {"A": (14, 17), "B": (9, 14)}
    assert _moved(result) == []


# --- params and the seam --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "word"),
    [({"rule": "magic"}, "magic"), ({"rule": 3}, "rule"), ({"speed": 1}, "speed")],
)
def test_a_bad_param_is_a_named_issue(params: dict[str, Any], word: str) -> None:
    result = _run(_job("A", 3, 20), **params)
    assert result.schedule.status == "UNKNOWN"
    (issue,) = result.issues
    assert issue.code == "invalid_method_param"
    assert issue.path.startswith(f"profile.method_params.{NAME}")
    assert word in issue.message


def test_the_registry_describes_the_solver_honestly() -> None:
    (info,) = [i for i in registry.available() if i.name == NAME]
    assert info.deterministic
    needed = {
        Feature.ALTERNATIVES, Feature.CALENDARS, Feature.PAUSE, Feature.LAGS,
        Feature.IN_PROGRESS, Feature.MACHINE_STATE, Feature.PINS,
    }  # fmt: skip
    assert needed <= info.capabilities


def test_moved_jobs_are_in_a_schedule_dump_only_when_there_are_some() -> None:
    # Stored schedules were digested before the field existed.
    kept = _run(_job("A", 3, 20)).schedule.model_dump(mode="json")
    assert "moved_forward" not in kept
    late = _run(_job("A", 10, 4)).schedule.model_dump(mode="json")
    assert late["moved_forward"] == [{"job_id": "A", "needed_start": -6.0}]


def test_random_shops_verify_or_name_the_reason() -> None:
    """Every feature mix: a verified plan, or a refusal by name. Never a wrong plan or a crash."""
    verified = 0
    for seed in PROPERTY_SEEDS:
        request = random_request(seed)
        result = solve(request, solver=registry.get(NAME))
        if result.schedule.status == "FEASIBLE":
            assert result.verified, f"seed {seed}: {result.issues}"
            verified += 1
            continue
        codes = {issue.code for issue in result.issues}
        assert codes and "solver_error" not in codes, f"seed {seed}: {codes}"
    assert verified, "no random shop was planned"
