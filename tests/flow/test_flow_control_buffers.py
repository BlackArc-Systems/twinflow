"""Buffer math of the engine, worked by hand. Times are seconds; H is one hour."""

from __future__ import annotations

import math
from importlib import import_module
from typing import Any

import pytest

H = 3600.0
DAY_SHIFTS = ((8 * H, 16 * H), (32 * H, 40 * H))
"""Open 08:00 to 16:00 on two days, counted from midnight of the first."""


def _engine() -> Any:
    return import_module("twinflow.scheduling.flow_control.buffers")


def _step(step_id: str, run_hours: float = 0.0, **extra: Any) -> Any:
    given = {"center_id": "CUT", "run_seconds": run_hours * H, **extra}
    return _engine().FlowStep(step_id=step_id, **given)


def _vendor(step_id: str, hours: float) -> Any:
    return _step(step_id, center_id=None, vendor_seconds=hours * H)


def _job(due_hours: float | None, *steps: Any, **extra: Any) -> Any:
    due = None if due_hours is None else due_hours * H
    return _engine().FlowJob(job_id="WO-1", due=due, steps=steps, **extra)


def _ratio(ratio: float | None = None, *, hours: float | None = None) -> Any:
    fixed = None if hours is None else hours * H
    return _engine().BufferSettings(ratio=ratio, shipping_buffer_seconds=fixed)


def _status(job: Any, ratio: float, at_hours: float = 0.0) -> Any:
    return _engine().buffer_status(job, _ratio(ratio), at_hours * H)


# --- work time and buffer size -------------------------------------------------------------------


def test_work_time_is_the_whole_route_and_work_left_is_what_is_not_done() -> None:
    first = _step("10", 4, setup_seconds=1 * H, move_seconds=0.5 * H, done_share=1.0)
    second = _step("20", 6, setup_seconds=1 * H, move_seconds=1 * H)
    # step 10 is done: 1 + 4 + 0.5 = 5.5 h. Step 20 is 1 + 6 + 1 = 8 h
    job = _job(40, first, second)
    assert _engine().work_time(job) == pytest.approx(13.5 * H)
    assert _engine().work_left(job) == pytest.approx(8 * H)


def test_work_left_takes_off_the_finished_share_of_a_step() -> None:
    # (2 + 6) h x (1 - 0.25) = 6 h
    job = _job(40, _step("10", 6, setup_seconds=2 * H, done_share=0.25))
    assert _engine().work_time(job) == pytest.approx(8 * H)
    assert _engine().work_left(job) == pytest.approx(6 * H)


def test_vendor_time_is_not_work_time() -> None:
    job = _job(200, _step("10", 4), _vendor("20", 72), _step("30", 2))
    assert _engine().work_time(job) == pytest.approx(6 * H)
    assert _engine().buffer_size(job, _ratio(2)) == pytest.approx(12 * H)


def test_buffer_is_work_time_times_the_ratio() -> None:
    assert _engine().buffer_size(_job(40, _step("10", 8)), _ratio(1.5)) == pytest.approx(12 * H)


def test_the_buffer_keeps_its_size_while_work_gets_done() -> None:
    for done in (0.0, 0.5, 1.0):
        job = _job(40, _step("10", 8, done_share=done), _step("20", 1))
        assert _engine().buffer_size(job, _ratio(1)) == pytest.approx(9 * H)


def test_the_ratio_of_the_order_wins_over_the_policy() -> None:
    job = _job(40, _step("10", 8), buffer_ratio=0.5)
    assert _engine().buffer_size(job, _ratio(3)) == pytest.approx(4 * H)
    assert _engine().buffer_size(job, _ratio(hours=20)) == pytest.approx(4 * H)
    assert _engine().buffer_size(job, _ratio()) == pytest.approx(4 * H)


def test_a_fixed_buffer_does_not_depend_on_the_work() -> None:
    for hours in (1, 8):
        job = _job(40, _step("10", hours))
        assert _engine().buffer_size(job, _ratio(hours=16)) == pytest.approx(16 * H)


def test_without_any_ratio_the_buffer_is_a_named_error_and_never_a_guess() -> None:
    engine = _engine()
    job = _job(40, _step("10", 8))
    with pytest.raises(engine.BufferRatioMissing, match="WO-1"):
        engine.buffer_size(job, _ratio())
    with pytest.raises(engine.BufferRatioMissing, match="WO-1"):
        engine.buffer_status(job, _ratio(), 0.0)


# --- zones ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("used", "expected"),
    [
        (-2.0, "green"),
        (0.0, "green"),
        (0.3333, "green"),
        (1 / 3, "yellow"),
        (0.5, "yellow"),
        (2 / 3, "yellow"),
        (0.6667, "red"),
        (1.0, "red"),
        (5.0, "red"),
    ],
)
def test_zone_edges(used: float, expected: str) -> None:
    assert _engine().zone(used) == expected


@pytest.mark.parametrize("used", [-1.0, 0.5, 1.0])
def test_past_due_is_black_at_any_share(used: float) -> None:
    assert _engine().zone(used, past_due=True) == "black"


# --- status --------------------------------------------------------------------------------------


def test_buffer_used_by_hand() -> None:
    # 20 h to due, 8 h of work: 12 h to spare. Buffer 8 x 2 = 16 h. Used 1 - 12/16 = 0.25
    status = _status(_job(20, _step("10", 8)), 2)
    assert status.buffer_seconds == pytest.approx(16 * H)
    assert status.seconds_to_due == pytest.approx(20 * H)
    assert status.used == pytest.approx(0.25)
    assert status.zone == "green"


@pytest.mark.parametrize(
    ("at_seconds", "expected"),
    [
        # 3 h of work, ratio 1, due at 6 h: 3 h to spare at 0, one third gone at 1 h
        (1 * H - 1, "green"),
        (1 * H, "yellow"),
        (2 * H, "yellow"),
        (2 * H + 1, "red"),
        (3 * H, "red"),
        (6 * H, "red"),
        (6 * H + 1, "black"),
    ],
)
def test_the_zone_changes_at_the_exact_second(at_seconds: float, expected: str) -> None:
    """Float noise must not move an edge: 1 - 3600/10800 is a hair over 2/3 in floats."""
    status = _engine().buffer_status(_job(6, _step("10", 3)), _ratio(1), at_seconds)
    assert status.zone == expected


def test_closed_time_uses_no_buffer() -> None:
    # Due 40 h. Open 08-16 on both days: 16 h to due, 4 h of work, 12 h to spare, buffer 16 h
    job = _job(40, _step("10", 4, calendar=DAY_SHIFTS))
    assert _status(job, 4, at_hours=0).used == pytest.approx(0.25)
    # From 16:00 to 08:00 the plant is closed: 8 h to due, 4 h to spare, used 0.75 all night
    assert _status(job, 4, at_hours=16).used == pytest.approx(0.75)
    assert _status(job, 4, at_hours=31).used == pytest.approx(0.75)


def test_each_step_counts_in_the_hours_of_its_own_center() -> None:
    # Due 36 h. Oven step, 6 h: 32-36 and 14-16, so it starts at 14. Cut step, 3 h, always
    # open: starts at 11. 11 h to spare, buffer 9 h, used 1 - 11/9
    cut = _step("10", 3)
    oven = _step("20", 6, center_id="OVEN", calendar=DAY_SHIFTS)
    assert _status(_job(36, cut, oven), 1).used == pytest.approx(1 - 11 / 9)


def test_vendor_time_runs_on_the_clock_and_not_in_shifts() -> None:
    # Due 40 h. Step 30, 2 h: from 38. Vendor 24 h: from 14. Step 10, 4 h: from 10.
    # Open from 8, so 2 h to spare. Buffer (4 + 2) x 1 = 6 h. Used 1 - 2/6
    first = _step("10", 4, calendar=DAY_SHIFTS)
    last = _step("30", 2, calendar=DAY_SHIFTS)
    status = _status(_job(40, first, _vendor("20", 24), last), 1)
    assert status.used == pytest.approx(2 / 3)


def test_too_little_time_uses_more_than_the_whole_buffer() -> None:
    # 5 h to due, 8 h of work: 3 h short. Buffer 8 h. Used 1 + 3/8
    status = _status(_job(5, _step("10", 8)), 1)
    assert status.used == pytest.approx(1.375)
    assert status.zone == "red"


def test_an_order_without_a_due_date_has_no_status() -> None:
    assert _status(_job(None, _step("10", 8)), 1) is None


def test_closing_a_step_does_not_turn_a_red_job_green() -> None:
    # Step 10 (8 h) ends at 8 h, step 20 (1 h) is left, due 11 h: 2 h to spare of a 9 h buffer,
    # used 1 - 2/9. A buffer on the work left would be 1 h, and the job would jump to green
    before = _job(11, _step("10", 8, done_share=0.999), _step("20", 1))
    after = _job(11, _step("10", 8, done_share=1.0), _step("20", 1))
    assert _status(before, 1, at_hours=8).zone == "red"
    status = _status(after, 1, at_hours=8)
    assert (status.used, status.zone) == (pytest.approx(7 / 9), "red")


@pytest.mark.parametrize(
    ("due_hours", "used", "zone"),
    # 24 h at the vendor, buffer 4 x 1 = 4 h: 6 h to spare, or 14 h short, or past due
    [(30, 1 - 6 / 4, "green"), (10, 1 + 14 / 4, "red"), (-1, 1 + 24 / 4, "black")],
)
def test_an_order_with_only_vendor_time_left_keeps_its_buffer(
    due_hours: float, used: float, zone: str
) -> None:
    done = _step("10", 4, done_share=1.0)
    status = _status(_job(due_hours, done, _vendor("20", 24)), 1)
    assert status.buffer_seconds == pytest.approx(4 * H)
    assert (status.used, status.zone) == (pytest.approx(used), zone)


@pytest.mark.parametrize(("due_hours", "zone"), [(30, "green"), (10, "red"), (-1, "black")])
def test_a_job_with_no_work_at_all_does_not_divide_by_zero(due_hours: float, zone: str) -> None:
    status = _status(_job(due_hours, _vendor("20", 24)), 1)
    assert (status.buffer_seconds, status.zone) == (0.0, zone)


# --- threat level --------------------------------------------------------------------------------


def test_threat_level_is_work_left_over_buffer_left() -> None:
    # half of the work left, a quarter of the buffer left
    assert _engine().threat_level(0.5, 0.25) == pytest.approx(2.0)


@pytest.mark.parametrize("buffer_left", [0.0, -0.4])
def test_no_buffer_left_is_the_highest_threat(buffer_left: float) -> None:
    assert _engine().threat_level(0.01, buffer_left) == math.inf
    assert _engine().threat_level(0.0, buffer_left) == math.inf


def test_status_threat_counts_the_finished_steps_in_the_share_of_work() -> None:
    # Step 10 (6 h) is done, step 20 (2 h) is left: 2/8 of the work.
    # Due 5 h: 3 h to spare, buffer 8 x 2 = 16 h, so 3/16 of it is left. (1/4) / (3/16) = 4/3
    job = _job(5, _step("10", 6, done_share=1.0), _step("20", 2))
    assert _status(job, 2).threat_level == pytest.approx(4 / 3)
