"""Buffer math: how much of its safety time an order has used (Drumbeat COMP-003).

Times are seconds from `as_of`. The buffer is the work time of the whole route times a ratio,
or a fixed time, so it keeps its size while work gets done. Vendor time adds no buffer.

The spare time is what is left between now and the latest start that still meets the due date.
That start is found by walking back from the due date through the open steps, each in its own
calendar and a vendor step in clock time. The share used is 1 - spare time / buffer.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, TypeAlias

from twinflow.scheduling.calendar_math import Intervals, finish_after_work, work_seconds

Zone: TypeAlias = Literal["green", "yellow", "red", "black"]

SHARE_TOLERANCE = 1e-9
"""Shares closer than this are the same, so float noise never moves a zone edge."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowStep:
    """One step of a route. `center_id` None: the work is at a vendor.

    `done_share` is the finished share, 0 to 1. `vendor_seconds` is clock time. `calendar` is
    the center's working time, None when it is always open.
    """

    step_id: str
    center_id: str | None
    setup_seconds: float = 0.0
    run_seconds: float = 0.0
    move_seconds: float = 0.0
    done_share: float = 0.0
    vendor_seconds: float = 0.0
    calendar: Intervals = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowJob:
    """An order with its whole route in order, finished steps too."""

    job_id: str
    due: float | None
    steps: tuple[FlowStep, ...]
    buffer_ratio: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BufferSettings:
    """The buffer of every order without its own ratio. `ratio` wins over the fixed time."""

    ratio: float | None = None
    shipping_buffer_seconds: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BufferStatus:
    """`used` is not clamped: under 0 with time to spare beyond the buffer, over 1 when short.

    `seconds_to_due` is working time, 0 when past due. `threat_level` is `math.inf` when no
    buffer is left.
    """

    buffer_seconds: float
    seconds_to_due: float
    used: float
    zone: Zone
    threat_level: float


class BufferRatioMissing(ValueError):
    """Neither the order nor the settings give a buffer. There is no built-in ratio."""

    def __init__(self, job_id: str) -> None:
        super().__init__(f"{job_id} has no buffer ratio, and the settings give no buffer")
        self.job_id = job_id


def work_time(job: FlowJob) -> float:
    """Setup, run and move time of the whole route, finished steps too."""
    return math.fsum(_step_work(step) for step in job.steps)


def work_left(job: FlowJob) -> float:
    """The part of `work_time` that is not done."""
    return math.fsum(_step_work(step) * (1.0 - step.done_share) for step in job.steps)


def buffer_size(job: FlowJob, settings: BufferSettings) -> float:
    """The order's own ratio first, then the settings; BufferRatioMissing without either."""
    ratio = settings.ratio if job.buffer_ratio is None else job.buffer_ratio
    if ratio is not None:
        return work_time(job) * ratio
    if settings.shipping_buffer_seconds is not None:
        return settings.shipping_buffer_seconds
    raise BufferRatioMissing(job.job_id)


def buffer_status(job: FlowJob, settings: BufferSettings, at: float) -> BufferStatus | None:
    """Where the order stands at `at`; None without a due date."""
    size = buffer_size(job, settings)
    if job.due is None:
        return None
    open_steps = [step for step in job.steps if step.done_share < 1.0]
    calendar = next((s.calendar for s in open_steps if s.center_id is not None), None)
    end = max(job.due, at)
    used = _share_used(_spare_time(open_steps, calendar, at, end), size)
    work = work_time(job)
    return BufferStatus(
        buffer_seconds=size,
        seconds_to_due=work_seconds(calendar, at, end),
        used=used,
        zone=zone(used, past_due=at > job.due),
        threat_level=threat_level(work_left(job) / work if work else 0.0, 1.0 - used),
    )


def zone(used: float, *, past_due: bool = False) -> Zone:
    """Under 1/3 green, up to and with 2/3 yellow, then red. Past due is black."""
    if past_due:
        return "black"
    if used < 1 / 3 - SHARE_TOLERANCE:
        return "green"
    return "yellow" if used <= 2 / 3 + SHARE_TOLERANCE else "red"


def threat_level(work_left_share: float, buffer_left_share: float) -> float:
    """Share of work left over share of buffer left; `math.inf` when no buffer is left."""
    if buffer_left_share <= SHARE_TOLERANCE:
        return math.inf
    return work_left_share / buffer_left_share


def _step_work(step: FlowStep) -> float:
    return step.setup_seconds + step.run_seconds + step.move_seconds


def _time_left(step: FlowStep) -> float:
    return (_step_work(step) + step.vendor_seconds) * (1.0 - step.done_share)


def _share_used(spare: float, size: float) -> float:
    """1 - spare / size. An order without any buffer has used it all or nothing."""
    if size > 0:
        return 1.0 - spare / size
    return 0.0 if spare > 0 else 1.0


def _spare_time(
    open_steps: Sequence[FlowStep], calendar: Intervals, at: float, end: float
) -> float:
    """Working time from `at` to the latest start; negative: the time that does not fit."""
    latest = end
    for index in range(len(open_steps) - 1, -1, -1):
        step = open_steps[index]
        own_calendar = step.calendar if step.center_id is not None else None
        start = _latest_start(own_calendar, latest, _time_left(step))
        if start is None or start < at:
            fits = work_seconds(own_calendar, at, latest)
            return fits - math.fsum(_time_left(left) for left in open_steps[: index + 1])
        latest = start
    return work_seconds(calendar, at, latest)


def _latest_start(calendar: Intervals, end: float, seconds: float) -> float | None:
    """The latest start that does `seconds` of work by `end`: `finish_after_work` in a mirror.

    None when the calendar holds too little time before `end`.
    """
    mirror = None if calendar is None else [(-hi, -lo) for lo, hi in reversed(calendar)]
    start = finish_after_work(mirror, -end, seconds)
    return None if start is None else -start
