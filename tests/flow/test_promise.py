"""The planned-load promise date, worked by hand. H is one hour."""

from __future__ import annotations

from typing import Any

import pytest

from twinflow.scheduling import (
    Assignment,
    BufferRatioMissing,
    BufferSettings,
    DrumLane,
    FlowJob,
    FlowStep,
    Problem,
    Promise,
    Schedule,
    UnknownDrum,
    drum_lanes,
    promise_date,
)

H = 3600.0
DAYS = tuple(((24 * day + 8) * H, (24 * day + 16) * H) for day in range(3))
"""Open 08:00 to 16:00 on three days."""
FOUR_HOURS = BufferSettings(shipping_buffer_seconds=4 * H)


def _step(step_id: str, hours: float, center: str = "CUT", **extra: Any) -> FlowStep:
    return FlowStep(step_id=step_id, center_id=center, run_seconds=hours * H, **extra)


def _job(*steps: FlowStep) -> FlowJob:
    return FlowJob(job_id="QUOTE", due=None, steps=steps)


def _lane(*busy: tuple[float, float], machine: str = "M1", **extra: Any) -> DrumLane:
    planned = tuple((start * H, end * H) for start, end in busy)
    return DrumLane(machine_id=machine, center_id="MILL", busy=planned, **extra)


def _promise(job: FlowJob, *lanes: DrumLane, settings: BufferSettings = FOUR_HOURS) -> Promise:
    promise = promise_date(job, lanes, settings, 0.0)
    assert promise is not None
    return promise


ROUTE = (_step("10", 2), _step("20", 3, "MILL"), _step("30", 1, "PACK"))


def test_the_first_gap_that_holds_the_drum_work_gives_the_date() -> None:
    # at the drum at 2. The gap 4-6 is too short for 3 h, 8-11 holds it. Pack 11-12, half of 4 h
    promise = _promise(_job(*ROUTE), _lane((0, 4), (6, 8), (11, 30)))
    assert promise == Promise(
        date=14 * H,
        earliest=12 * H,
        buffer_seconds=2 * H,
        limiting_center="MILL",
        drum_start=8 * H,
        drum_seconds=3 * H,
    )


def test_a_full_drum_puts_the_job_behind_the_planned_work() -> None:
    assert _promise(_job(*ROUTE), _lane((0, 4), (4, 30))).drum_start == 30 * H


def test_the_work_before_the_drum_comes_first() -> None:
    assert _promise(_job(*ROUTE), _lane()).drum_start == 2 * H


def test_the_machine_that_ends_first_takes_the_job() -> None:
    job = _job(_step("10", 3, "MILL"))
    # M1 is free at 5: ends at 8. M2 is free at 3 but half as fast: ends at 9
    promise = _promise(job, _lane((0, 5)), _lane((0, 3), machine="M2", speed=0.5))
    assert (promise.drum_start, promise.earliest) == (5 * H, 8 * H)


def test_drum_work_may_pause_overnight_but_not_around_another_job() -> None:
    job = _job(_step("10", 4, "MILL", calendar=DAYS))
    # day 0: 14:00 to 16:00, then day 1 from 08:00 to 10:00 (34)
    promise = _promise(job, _lane((8, 14), calendar=DAYS))
    assert (promise.drum_start, promise.earliest) == (14 * H, 34 * H)
    # with a job at 09:00 on day 1 it starts behind that job, at 11:00 (35), and ends at 15:00
    promise = _promise(job, _lane((8, 14), (33, 35), calendar=DAYS))
    assert (promise.drum_start, promise.earliest) == (35 * H, 39 * H)
    # half of the buffer: 15:00 to 16:00, then 08:00 to 09:00 on day 2 (57)
    assert promise.date == 57 * H


def test_vendor_time_runs_on_the_clock() -> None:
    vendor = FlowStep(step_id="20", center_id=None, vendor_seconds=48 * H)
    assert _promise(_job(_step("10", 3, "MILL"), vendor), _lane()).earliest == 51 * H


def test_two_visits_do_not_overlap_each_other() -> None:
    job = _job(
        _step("10", 3, "MILL", predecessors=()),
        _step("20", 2, "MILL", predecessors=()),
    )
    promise = _promise(job, _lane())
    assert (promise.earliest, promise.drum_seconds) == (5 * H, 5 * H)


def test_a_job_that_skips_the_drum_has_no_limiting_center() -> None:
    promise = _promise(_job(_step("10", 6)), _lane((0, 30)))
    assert (promise.earliest, promise.limiting_center) == (6 * H, None)
    assert (promise.drum_start, promise.drum_seconds) == (None, 0.0)


def test_the_date_rounds_up_to_a_whole_second() -> None:
    settings = BufferSettings(shipping_buffer_seconds=1.0, whole_seconds=True)
    step = FlowStep(step_id="10", center_id="MILL", run_seconds=10.2)
    promise = _promise(_job(step), _lane(), settings=settings)
    assert (promise.earliest, promise.date) == (11.0, 11.0)


def test_no_date_when_the_calendars_end_first() -> None:
    job = _job(_step("10", 25, "MILL", calendar=DAYS))
    assert promise_date(job, [_lane(calendar=DAYS)], FOUR_HOURS, 0.0) is None


def test_no_buffer_is_a_named_error() -> None:
    with pytest.raises(BufferRatioMissing, match="QUOTE"):
        promise_date(_job(*ROUTE), [_lane()], BufferSettings(), 0.0)


def _shop() -> Problem:
    calendar = {"id": "day", "intervals": DAYS}
    machines = [
        {
            "id": "M1",
            "work_center_id": "MILL",
            "calendar_id": "day",
            "state": {"available_from": 9 * H},
        },
        {"id": "M2", "work_center_id": "MILL"},
        {"id": "S1", "work_center_id": "CUT"},
    ]
    return Problem.model_validate(
        {
            "id": "shop",
            "jobs": [],
            "machines": machines,
            "work_centers": [{"id": "MILL"}, {"id": "CUT"}],
            "calendars": [calendar],
        }
    )


def test_lanes_read_the_plan_the_calendar_and_the_state_of_each_drum_machine() -> None:
    placed = [("B", "M1", 12), ("A", "M1", 9), ("C", "S1", 9)]
    plan = Schedule(
        status="FEASIBLE",
        assignments=tuple(
            Assignment(
                operation_id=op, machine_id=machine, start=h * H, setup_end=h * H, end=(h + 2) * H
            )
            for op, machine, h in placed
        ),
        solver="edd",
        elapsed_seconds=0.0,
    )
    first, second = drum_lanes(_shop(), plan, "MILL", {"M2": 0.8})
    assert first == _lane((9, 11), (12, 14), calendar=DAYS, free_from=9 * H)
    assert second == _lane(machine="M2", speed=0.8)
    assert drum_lanes(_shop(), plan, "M1") == (first,)
    with pytest.raises(UnknownDrum, match="LASER"):
        drum_lanes(_shop(), plan, "LASER")
