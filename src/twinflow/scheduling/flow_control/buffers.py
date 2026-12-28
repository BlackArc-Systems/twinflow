"""Buffer math: how much of its safety time an order has used (Drumbeat COMP-003).

Times are seconds from `as_of`. The buffer is the work time of the whole route times a ratio,
or a fixed time, so it keeps its size while work gets done. Vendor time adds no buffer.

The spare time is what is left between now and the latest start that still meets the due date.
That start is found by walking back from the due date through the open steps, each in its own
calendar and a vendor step in clock time. When the route has branches, the path that has to start
first rules. The share used is 1 - spare time / buffer, and the order is released when it is 0.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from graphlib import TopologicalSorter
from typing import Literal, TypeAlias

from twinflow.scheduling.calendar_math import Intervals, finish_after_work, work_seconds
from twinflow.scheduling.setups import round_up_seconds

Zone: TypeAlias = Literal["green", "yellow", "red", "black"]

SHARE_TOLERANCE = 1e-9
"""Shares closer than this are the same, so float noise never moves a zone edge."""
TIME_TOLERANCE = 1e-7
"""Seconds below which two times are the same."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowStep:
    """One step of a route. `center_id` None: the work is at a vendor.

    `done_share` is the finished share, 0 to 1. `vendor_seconds` is clock time. `calendar` is
    the center's working time, None when it is always open. `predecessors` are the step ids this
    one follows: None is the step listed before it, `()` is none.
    """

    step_id: str
    center_id: str | None
    setup_seconds: float = 0.0
    run_seconds: float = 0.0
    move_seconds: float = 0.0
    done_share: float = 0.0
    vendor_seconds: float = 0.0
    calendar: Intervals = None
    predecessors: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FlowJob:
    """An order with its whole route, finished steps too and cancelled steps not.

    The order of `steps` matters only for a step that does not name its predecessors.
    """

    job_id: str
    due: float | None
    steps: tuple[FlowStep, ...]
    buffer_ratio: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class BufferSettings:
    """The buffer of every order without its own ratio. `ratio` wins over the fixed time.

    `constraint_buffer_seconds` is the fixed time in front of the drum, read by `rope_date`
    only. `whole_seconds` rounds a release date up to a whole second.
    """

    ratio: float | None = None
    shipping_buffer_seconds: float | None = None
    constraint_buffer_seconds: float | None = None
    whole_seconds: bool = False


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


def route_predecessors(steps: Sequence[FlowStep]) -> dict[str, tuple[str, ...]]:
    """What each step follows; without names, the step listed before it."""
    found: dict[str, tuple[str, ...]] = {}
    previous: tuple[str, ...] = ()
    for step in steps:
        found[step.step_id] = previous if step.predecessors is None else step.predecessors
        previous = (step.step_id,)
    return found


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
    end = max(job.due, at)
    start = _ruling_start(job, at, end)
    spare = -start.short if start.short > 0 else work_seconds(start.calendar, at, start.latest)
    used = _share_used(spare, size)
    work = work_time(job)
    return BufferStatus(
        buffer_seconds=size,
        seconds_to_due=work_seconds(start.calendar, at, end),
        used=used,
        zone=zone(used, past_due=at > job.due),
        threat_level=threat_level(work_left(job) / work if work else 0.0, 1.0 - used),
    )


def release_date(job: FlowJob, settings: BufferSettings, at: float) -> float | None:
    """The moment when none of the buffer is used; None without a due date.

    `-math.inf` when it lies before `at`: the calendars need not reach back to it.
    """
    size = buffer_size(job, settings)
    if job.due is None:
        return None
    start = _ruling_start(job, at, max(job.due, at))
    if start.short > 0:
        return -math.inf
    date = _latest_start(start.calendar, start.latest, size)
    if date is None or date < at - TIME_TOLERANCE:
        return -math.inf
    return max(round_up_seconds(date) if settings.whole_seconds else date, at)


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


@dataclass(frozen=True, slots=True)
class _Start:
    """The latest start of the path from one step to the end of the route.

    With `short` above 0 the path does not fit after `at`, by that much. `calendar` is that of
    the first open plant step on the path.
    """

    latest: float
    short: float
    calendar: Intervals


def _ruling_start(job: FlowJob, at: float, end: float) -> _Start:
    """The start of the path that has to start first, or that is short by the most."""
    before = route_predecessors(job.steps)
    followers: dict[str, list[str]] = {step.step_id: [] for step in job.steps}
    for step_id, earlier in before.items():
        for previous in earlier:
            followers[previous].append(step_id)
    steps = {step.step_id: step for step in job.steps}
    done = _Start(latest=end, short=0.0, calendar=None)
    starts: dict[str, _Start] = {}
    for step_id in reversed(list(TopologicalSorter(before).static_order())):
        after = min((starts[later] for later in followers[step_id]), key=_urgency, default=done)
        starts[step_id] = _start_before(steps[step_id], after, at)
    first = sorted(step_id for step_id, earlier in before.items() if not earlier)
    return min((starts[step_id] for step_id in first), key=_urgency, default=done)


def _urgency(start: _Start) -> tuple[float, float]:
    return -start.short, start.latest


def _start_before(step: FlowStep, after: _Start, at: float) -> _Start:
    """The latest start of `step`, when the work behind it has to start at `after`."""
    in_plant = step.center_id is not None
    hours = step.calendar if in_plant else None
    calendar = hours if in_plant and step.done_share < 1.0 else after.calendar
    seconds = _time_left(step)
    if after.short > 0:
        return _Start(latest=at, short=after.short + seconds, calendar=calendar)
    start = _latest_start(hours, after.latest, seconds)
    if start is None or start < at:
        missing = max(0.0, seconds - work_seconds(hours, at, after.latest))
        return _Start(latest=at, short=missing, calendar=calendar)
    return _Start(latest=start, short=0.0, calendar=calendar)


def _latest_start(calendar: Intervals, end: float, seconds: float) -> float | None:
    """The latest start that does `seconds` of work by `end`: `finish_after_work` in a mirror.

    None when the calendar holds too little time before `end`.
    """
    mirror = None if calendar is None else [(-hi, -lo) for lo, hi in reversed(calendar)]
    start = finish_after_work(mirror, -end, seconds, TIME_TOLERANCE)
    return None if start is None else -start
