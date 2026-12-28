"""A promise date for a new job from the planned load of the drum (Drumbeat COMP-007).

The job takes the first gap at the drum that holds its drum work, so no planned step moves.
Every other center counts as free when the job gets there; `center_loads` says where that is
doubtful. The rest of the route follows the gap, a vendor in clock time. Half of the order's
buffer behind the last step gives the date.

The drum work uses the standard setup of the step, not a changeover that depends on the job in
front. Material is not checked.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from graphlib import TopologicalSorter

from twinflow.scheduling.calendar_math import Intervals, finish_after_work, next_working
from twinflow.scheduling.flow_control.buffers import (
    TIME_TOLERANCE,
    BufferSettings,
    FlowJob,
    FlowStep,
    buffer_size,
    route_predecessors,
)
from twinflow.scheduling.flow_control.rope import drum_machines
from twinflow.scheduling.model import Problem, Schedule
from twinflow.scheduling.setups import round_up_seconds

PROMISE_BUFFER_SHARE = 0.5
"""Share of the buffer behind the last step of a promised job."""


@dataclass(frozen=True, slots=True, kw_only=True)
class DrumLane:
    """One drum machine with its planned work. `busy` holds (start, end) pairs by start.

    `speed` is relative to the machine that the times of a `FlowStep` are for: 0.5 takes twice
    as long.
    """

    machine_id: str
    center_id: str
    busy: tuple[tuple[float, float], ...] = ()
    calendar: Intervals = None
    free_from: float = 0.0
    speed: float = 1.0


@dataclass(frozen=True, slots=True, kw_only=True)
class Promise:
    """`earliest` is the planned finish; `date` adds `buffer_seconds` of working time.

    `limiting_center`, `drum_start` and `drum_seconds` describe the drum work. They are None,
    None and 0 for a job that does not visit the drum.
    """

    date: float
    earliest: float
    buffer_seconds: float
    limiting_center: str | None
    drum_start: float | None
    drum_seconds: float


def drum_lanes(
    problem: Problem,
    schedule: Schedule,
    drum: str,
    speeds: Mapping[str, float] | None = None,
) -> tuple[DrumLane, ...]:
    """The machines of `drum` with the work `schedule` gives them. UnknownDrum as `drum_slots`.

    `speeds` maps machine ids to `DrumLane.speed`; a machine that is not in it has 1.
    """
    calendars = {calendar.id: calendar.intervals for calendar in problem.calendars}
    return tuple(
        DrumLane(
            machine_id=machine.id,
            center_id=machine.work_center_id,
            busy=tuple(
                sorted((a.start, a.end) for a in schedule.assignments if a.machine_id == machine.id)
            ),
            calendar=None if machine.calendar_id is None else calendars[machine.calendar_id],
            free_from=machine.state.available_from,
            speed=(speeds or {}).get(machine.id, 1.0),
        )
        for machine in drum_machines(problem, drum)
    )


def promise_date(
    job: FlowJob, lanes: Sequence[DrumLane], settings: BufferSettings, at: float
) -> Promise | None:
    """The date to promise for `job`, not started yet; its own due date is not read.

    A step at the center of `lanes` needs one of them. None when the calendars end first.
    BufferRatioMissing when neither the job nor the settings give a buffer.
    """
    buffer = buffer_size(job, settings) * PROMISE_BUFFER_SHARE
    drum_centers = {lane.center_id for lane in lanes}
    busy = {lane.machine_id: list(lane.busy) for lane in lanes}
    steps = {step.step_id: step for step in job.steps}
    links = route_predecessors(job.steps)
    reached: dict[str, _Reached] = {}
    drum_work: list[_Gap] = []
    last = _Reached(at, None)
    for step_id in TopologicalSorter(links).static_order():
        step = steps[step_id]
        before = max((reached[p] for p in links[step_id]), key=_time, default=_Reached(at, None))
        ready, seconds = before.time, _seconds(step)
        if step.center_id in drum_centers:
            gap = _first_gap(lanes, busy, ready, step.setup_seconds + step.run_seconds)
            if gap is None:
                return None
            drum_work.append(gap)
            busy[gap.machine_id] = sorted([*busy[gap.machine_id], (gap.start, gap.end)])
            ready, seconds = gap.end, step.move_seconds
        in_plant = step.center_id is not None
        end = _finish(step.calendar if in_plant else None, ready, seconds)
        if end is None:
            return None
        reached[step_id] = _Reached(end, step.calendar if in_plant else before.calendar)
        last = max(last, reached[step_id], key=_time)
    date = _finish(last.calendar, last.time, buffer)
    if date is None:
        return None
    first = min(drum_work, key=lambda gap: gap.start, default=None)
    return Promise(
        date=round_up_seconds(date) if settings.whole_seconds else date,
        earliest=round_up_seconds(last.time) if settings.whole_seconds else last.time,
        buffer_seconds=buffer,
        limiting_center=None if first is None else first.center_id,
        drum_start=None if first is None else first.start,
        drum_seconds=math.fsum(gap.seconds for gap in drum_work),
    )


@dataclass(frozen=True, slots=True)
class _Reached:
    """The end of a step, and the calendar of the last plant step up to there."""

    time: float
    calendar: Intervals


@dataclass(frozen=True, slots=True)
class _Gap:
    machine_id: str
    center_id: str
    start: float
    end: float
    seconds: float


def _time(reached: _Reached) -> float:
    return reached.time


def _seconds(step: FlowStep) -> float:
    if step.center_id is None:
        return step.vendor_seconds
    return step.setup_seconds + step.run_seconds + step.move_seconds


def _finish(calendar: Intervals, ready: float, seconds: float) -> float | None:
    return finish_after_work(calendar, ready, seconds, TIME_TOLERANCE)


def _first_gap(
    lanes: Sequence[DrumLane],
    busy: Mapping[str, Sequence[tuple[float, float]]],
    ready: float,
    seconds: float,
) -> _Gap | None:
    """The gap that ends first over all lanes, then the one on the lowest machine id."""
    gaps = (_lane_gap(lane, busy[lane.machine_id], ready, seconds / lane.speed) for lane in lanes)
    found = [gap for gap in gaps if gap is not None]
    return min(found, key=lambda gap: (gap.end, gap.machine_id), default=None)


def _lane_gap(
    lane: DrumLane, busy: Sequence[tuple[float, float]], ready: float, seconds: float
) -> _Gap | None:
    """The first place for the work between planned steps. It may pause while the shop is closed."""
    start = next_working(lane.calendar, max(ready, lane.free_from))
    for busy_start, busy_end in (*busy, (math.inf, math.inf)):
        end = None if start is None else _finish(lane.calendar, start, seconds)
        if start is None or end is None:
            return None
        if end <= busy_start + TIME_TOLERANCE:
            return _Gap(lane.machine_id, lane.center_id, start, end, seconds)
        start = next_working(lane.calendar, max(start, busy_end))
    return None
