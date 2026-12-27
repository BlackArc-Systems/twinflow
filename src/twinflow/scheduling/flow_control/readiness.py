"""Is the data good enough to plan with: checks, a grade and a buffer ratio (COMP-006).

- **A**: 90% of the open steps can be planned, and 90% of the standard times are near the
  actual times.
- **B**: the first part only.
- **C**: neither. Without open steps there is no proof, so that is a C too.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Literal, TypeAlias

Grade: TypeAlias = Literal["A", "B", "C"]

GOOD_PERCENT = 90
NEAR_SHARE = 0.25
"""A standard time is near when it is off by at most this share of the actual time."""
JOBS_FOR_RATIO = 20
NOTE_C = "The data is grade C: too many open steps miss a time, a center or a calendar."


@dataclass(frozen=True, slots=True, kw_only=True)
class StepData:
    """One open step. `work_seconds` is setup and run; None or 0 is a missing time.

    A step `outside` needs a vendor time, and no center or calendar.
    """

    order: str
    step: str
    work_seconds: float | None
    center_id: str | None
    has_calendar: bool
    outside: bool = False
    vendor_seconds: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class StepActual:
    """A finished step: the time it should take and the time it took."""

    order: str
    step: str
    standard_seconds: float
    actual_seconds: float


@dataclass(frozen=True, slots=True, kw_only=True)
class FinishedJob:
    """A finished order. `lead_seconds` is its real lead time, in working time."""

    order: str
    work_seconds: float
    lead_seconds: float


@dataclass(frozen=True, slots=True, kw_only=True)
class Check:
    """How many records passed one check."""

    name: str
    passed: int
    total: int

    @property
    def good(self) -> bool:
        return self.total > 0 and 100 * self.passed >= GOOD_PERCENT * self.total


@dataclass(frozen=True, slots=True, kw_only=True)
class Readiness:
    """The grade with its checks. `note` is empty unless the grade is C."""

    grade: Grade
    suggested_ratio: float | None
    note: str
    coverage: tuple[Check, ...]


def readiness_report(
    steps: Sequence[StepData], actuals: Sequence[StepActual], finished: Sequence[FinishedJob]
) -> Readiness:
    """Check the open steps and the actual times, and suggest a ratio from finished orders."""
    complete = _check("complete", (_complete(step) for step in steps))
    near = _check("actuals", (_near(actual) for actual in actuals))
    grade = _grade(complete, near)
    return Readiness(
        grade=grade,
        suggested_ratio=_suggested_ratio(finished),
        note=NOTE_C if grade == "C" else "",
        coverage=(
            _check("times", (_has_time(step) for step in steps)),
            _check("center", (_has_center(step) for step in steps)),
            _check("calendar", (_has_calendar(step) for step in steps)),
            complete,
            near,
        ),
    )


def _check(name: str, results: Iterable[bool]) -> Check:
    found = list(results)
    return Check(name=name, passed=sum(found), total=len(found))


def _has_time(step: StepData) -> bool:
    return bool(step.vendor_seconds if step.outside else step.work_seconds)


def _has_center(step: StepData) -> bool:
    return step.outside or step.center_id is not None


def _has_calendar(step: StepData) -> bool:
    return step.outside or step.has_calendar


def _complete(step: StepData) -> bool:
    return _has_time(step) and _has_center(step) and _has_calendar(step)


def _near(actual: StepActual) -> bool:
    off = abs(actual.standard_seconds - actual.actual_seconds)
    return off <= NEAR_SHARE * actual.actual_seconds


def _grade(complete: Check, near: Check) -> Grade:
    if not complete.good:
        return "C"
    return "A" if near.good else "B"


def _suggested_ratio(finished: Sequence[FinishedJob]) -> float | None:
    """Median of (half the lead time - work) / work, from enough jobs; None if not above 0."""
    ratios = [
        (job.lead_seconds / 2 - job.work_seconds) / job.work_seconds
        for job in finished
        if job.work_seconds > 0
    ]
    if len(ratios) < JOBS_FOR_RATIO:
        return None
    middle = median(ratios)
    return middle if middle > 0 else None
