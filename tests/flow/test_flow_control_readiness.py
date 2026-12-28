"""Data checks, the grade at its exact limits, and the suggested buffer ratio."""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest

H = 3600.0


def _engine() -> Any:
    return import_module("twinflow.scheduling.flow_control.readiness")


def _step(number: int, **changed: Any) -> Any:
    given = {"work_seconds": 1 * H, "center_id": "CUT", "has_calendar": True, **changed}
    return _engine().StepData(order=f"WO-{number}", step="10", **given)


def _steps(good: int, bad: int, **fault: Any) -> list[Any]:
    fault = fault or {"has_calendar": False}
    return [_step(n) for n in range(good)] + [_step(good + n, **fault) for n in range(bad)]


def _actual(number: int, standard_hours: float, actual_hours: float = 4.0) -> Any:
    return _engine().StepActual(
        order=f"WO-{number}",
        step="10",
        standard_seconds=standard_hours * H,
        actual_seconds=actual_hours * H,
    )


def _actuals(near: int, far: int) -> list[Any]:
    return [_actual(n, 4) for n in range(near)] + [_actual(near + n, 9) for n in range(far)]


def _finished(number: int, ratio: float, work_hours: float = 2.0) -> Any:
    """A job whose own ratio is `ratio`: lead = 2 x work x (1 + ratio)."""
    lead = 2 * work_hours * (1 + ratio)
    return _engine().FinishedJob(
        order=f"WO-{number}", work_seconds=work_hours * H, lead_seconds=lead * H
    )


def _report(steps: Any = (), actuals: Any = (), finished: Any = ()) -> Any:
    return _engine().readiness_report(steps, actuals, finished)


def _coverage(report: Any) -> dict[str, tuple[int, int]]:
    return {check.name: (check.passed, check.total) for check in report.coverage}


# --- checks --------------------------------------------------------------------------------------


def test_each_check_counts_its_own_gaps() -> None:
    steps = [
        _step(1),
        _step(2, work_seconds=None),
        _step(3, center_id=None),
        _step(4, has_calendar=False),
        _step(5, work_seconds=None, has_calendar=False),
    ]
    assert _coverage(_report(steps, _actuals(3, 1))) == {
        "times": (3, 5),
        "center": (4, 5),
        "calendar": (3, 5),
        "complete": (1, 5),
        "actuals": (3, 4),
    }


def test_a_time_of_zero_is_a_missing_time() -> None:
    assert _coverage(_report([_step(1, work_seconds=0.0)]))["times"] == (0, 1)


def test_an_outside_step_needs_a_vendor_time_and_no_center_or_calendar() -> None:
    outside = {"outside": True, "work_seconds": None, "center_id": None, "has_calendar": False}
    known = _step(1, **outside, vendor_seconds=24 * H)
    unknown = _step(2, **outside, vendor_seconds=None)
    coverage = _coverage(_report([known, unknown]))
    assert (coverage["times"], coverage["complete"]) == ((1, 2), (1, 2))
    assert (coverage["center"], coverage["calendar"]) == ((2, 2), (2, 2))


@pytest.mark.parametrize(
    ("standard_hours", "near"),
    # the job took 4 h, so 25% of the actual time is 1 h either way
    [(3.0, 1), (5.0, 1), (4.0, 1), (2.99, 0), (5.01, 0)],
)
def test_a_standard_is_near_within_a_quarter_of_the_actual(
    standard_hours: float, near: int
) -> None:
    assert _coverage(_report([_step(1)], [_actual(1, standard_hours)]))["actuals"] == (near, 1)


# --- grade ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("steps", "actuals", "grade"),
    [
        ((90, 10), (90, 10), "A"),
        ((90, 10), (89, 11), "B"),
        ((89, 11), (90, 10), "C"),
        ((89, 11), (89, 11), "C"),
        ((9, 1), (9, 1), "A"),
        ((100, 0), (100, 0), "A"),
    ],
)
def test_grade_at_the_exact_limits(
    steps: tuple[int, int], actuals: tuple[int, int], grade: str
) -> None:
    assert _report(_steps(*steps), _actuals(*actuals)).grade == grade


def test_no_actual_times_can_not_give_an_a() -> None:
    assert _report(_steps(10, 0)).grade == "B"


def test_no_open_steps_is_no_proof_of_good_data() -> None:
    assert _report((), _actuals(10, 0)).grade == "C"


def test_gaps_on_different_steps_add_up() -> None:
    """Each check alone passes at 90%, but only 8 of 10 steps can be planned."""
    steps = [*_steps(8, 1), _step(9, work_seconds=None)]
    report = _report(steps, _actuals(10, 0))
    assert _coverage(report)["complete"] == (8, 10)
    assert report.grade == "C"


def test_a_grade_c_answer_says_so() -> None:
    assert "grade C" in _report(_steps(1, 9)).note
    assert _report(_steps(10, 0), _actuals(10, 0)).note == ""


# --- suggested ratio -----------------------------------------------------------------------------


def test_the_ratio_of_one_job_by_hand() -> None:
    # work 2 h, real lead time 12 h: (12/2 - 2) / 2 = 2
    job = _engine().FinishedJob(order="WO-1", work_seconds=2 * H, lead_seconds=12 * H)
    assert _report(finished=[job] * 20).suggested_ratio == pytest.approx(2.0)


def test_twenty_jobs_give_the_median_and_not_the_mean() -> None:
    # ratios 1 to 19 and 100, in mixed order: median (10 + 11) / 2 = 10.5, mean 14.5
    ratios = [100, *range(19, 0, -2), *range(2, 19, 2)]
    jobs = [_finished(n, ratio) for n, ratio in enumerate(ratios)]
    assert len(jobs) == 20
    assert _report(finished=jobs).suggested_ratio == pytest.approx(10.5)


def test_nineteen_jobs_give_no_ratio() -> None:
    jobs = [_finished(n, 2) for n in range(19)]
    assert _report(finished=jobs).suggested_ratio is None
    assert _report(finished=[*jobs, _finished(19, 2)]).suggested_ratio == pytest.approx(2.0)


def test_a_job_without_work_time_is_not_one_of_the_twenty() -> None:
    empty = _engine().FinishedJob(order="WO-99", work_seconds=0.0, lead_seconds=8 * H)
    jobs = [_finished(n, 2) for n in range(19)]
    assert _report(finished=[*jobs, empty]).suggested_ratio is None


@pytest.mark.parametrize("ratio", [0.0, -0.5])
def test_a_ratio_that_no_policy_accepts_is_not_suggested(ratio: float) -> None:
    # -0.5: work 2 h, lead 2 h, so half of the lead time is less than the work
    assert _report(finished=[_finished(n, ratio) for n in range(20)]).suggested_ratio is None


def test_the_suggestion_does_not_change_the_grade() -> None:
    jobs = [_finished(n, 2) for n in range(20)]
    assert _report(_steps(1, 9), (), jobs).grade == "C"
