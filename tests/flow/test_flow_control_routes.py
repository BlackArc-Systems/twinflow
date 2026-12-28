"""Buffers and release dates on routes with branches, waits and cancelled steps.

The time left follows the path that needs the earliest start. The buffer is the work time of the
whole route. A wait runs on the clock from the end of its step and adds no buffer.
`AS_OF` is Monday 2026-10-05 at noon: due today is 12 h from now, 2026-10-07 is 60 h.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest
from _flow_shop import Data, daily_hours, order, snapshot, step

H = 3600.0
DAY_SHIFTS = ((8 * H, 16 * H), (32 * H, 40 * H))
MACHINES = {"CUT-1": "CUT", "PRESS-1": "PRESS", "PACK-1": "PACK"}


def _step(step_id: str, run_hours: float, *before: str, **extra: Any) -> Any:
    """A step after the steps in `before`; with none it starts the route."""
    given = {"center_id": "CUT", "run_seconds": run_hours * H, "predecessors": before, **extra}
    return import_module("twinflow.scheduling").FlowStep(step_id=step_id, **given)


def _status(due_hours: float, *steps: Any, ratio: float = 1.0) -> Any:
    engine = import_module("twinflow.scheduling")
    job = engine.FlowJob(job_id="WO-1", due=due_hours * H, steps=steps)
    return engine.buffer_status(job, engine.BufferSettings(ratio=ratio), 0.0)


def _numbers(status: Any) -> tuple[Any, ...]:
    """Buffer in hours, share used, threat level."""
    return pytest.approx((status.buffer_seconds / H, status.used, status.threat_level))


# --- branches in the engine ----------------------------------------------------------------------


@pytest.mark.parametrize(("cut", "press"), [(6, 2), (2, 6)])
def test_the_longest_branch_sets_the_time_left(cut: float, press: float) -> None:
    # 12 - (6 + 2) = 4 h to spare of a 6 + 2 + 2 = 10 h buffer: 0.6 used. Threat 1 / 0.4
    steps = _step("10", cut), _step("20", press), _step("30", 2, "10", "20")
    assert _numbers(_status(12, *steps)) == (10, 0.6, 2.5)


@pytest.mark.parametrize(
    ("done", "used", "threat"),
    [
        ("10", 0.2, 0.5),  # 12 - (2 + 2) = 8 h to spare. 4 of 10 h left: 0.4 / 0.8
        ("20", 0.6, 2.0),  # 12 - (6 + 2) = 4 h to spare. 8 of 10 h left: 0.8 / 0.4
    ],
)
def test_a_finished_branch_takes_no_time_and_keeps_its_buffer(
    done: str, used: float, threat: float
) -> None:
    steps = (
        _step("10", 6, done_share=float(done == "10")),
        _step("20", 2, done_share=float(done == "20")),
        _step("30", 2, "10", "20"),
    )
    assert _numbers(_status(12, *steps)) == (10, used, threat)


def test_two_branches_that_do_not_fit_are_short_by_the_longer_one() -> None:
    # 12 - (10 + 4) = 2 h short of an 18 h buffer
    steps = _step("10", 10), _step("20", 4), _step("30", 4, "10", "20")
    assert _status(12, *steps).used == pytest.approx(1 + 2 / 18)


@pytest.mark.parametrize(
    ("vendor_hours", "used"),
    [
        (24, -0.5),  # 40 - (2 + 24 + 2) = 12 h to spare of 8 h
        (1, -3.25),  # the other branch is longer: 40 - (4 + 2) = 34 h to spare of 8 h
    ],
)
def test_vendor_time_counts_in_its_own_branch(vendor_hours: float, used: float) -> None:
    vendor = _step("30", 0, "20", center_id=None, vendor_seconds=vendor_hours * H)
    steps = _step("10", 4), _step("20", 2), vendor, _step("40", 2, "10", "30")
    status = _status(40, *steps)
    assert (status.buffer_seconds / H, status.used) == pytest.approx((8, used))


@pytest.mark.parametrize(
    ("shift_hours", "to_due", "used"),
    [
        # Step 30 starts at 39 h, and step 20 (always open) at 34 h.
        # 2 h in shifts start at 37 h, so step 20 rules: 34 h to spare of 8 h
        (2, 40, 1 - 34 / 8),
        # 6 h in shifts start at 33 h, so step 10 rules: 8 + 1 = 9 open hours to spare of 12 h
        (6, 16, 1 - 9 / 12),
    ],
)
def test_the_branch_that_starts_first_gives_the_hours_to_count_in(
    shift_hours: float, to_due: float, used: float
) -> None:
    steps = (
        _step("10", shift_hours, calendar=DAY_SHIFTS),
        _step("20", 5),
        _step("30", 1, "10", "20"),
    )
    status = _status(40, *steps)
    assert (status.seconds_to_due / H, status.used) == pytest.approx((to_due, used))


def test_the_steps_may_be_listed_in_any_order() -> None:
    steps = _step("5", 2, "10", "20"), _step("10", 6), _step("20", 2)
    assert _numbers(_status(12, *steps)) == (10, 0.6, 2.5)


def test_a_step_without_predecessors_named_follows_the_step_before_it() -> None:
    # Step 30 follows step 20 only: 2 + 2 = 4 h. Step 10 is longer: 12 - 6 = 6 h to spare of 10 h
    steps = _step("10", 6), _step("20", 2), _step("30", 2, predecessors=None)
    assert _status(12, *steps).used == pytest.approx(0.4)


@pytest.mark.parametrize("calendar", [None, ((0.0, 12 * H),)])
def test_a_straight_route_gives_the_same_numbers_named_or_not(calendar: Any) -> None:
    # 12 - (4 + 3 + 1) = 4 h to spare of 8 h
    named = _step("10", 4), _step("20", 3, "10"), _step("30", 1, "20")
    plain = tuple(_step(s.step_id, s.run_seconds / H, predecessors=None) for s in named)
    for steps in (named, plain):
        steps = tuple(_replace(s, calendar=calendar) for s in steps)
        assert _numbers(_status(12, *steps)) == (8, 0.5, 2.0)


def _replace(flow_step: Any, **changes: Any) -> Any:
    return import_module("dataclasses").replace(flow_step, **changes)


# --- the same rules on a snapshot ----------------------------------------------------------------


def _policy(**settings: Any) -> dict[str, Any]:
    flow_control = {"release_rule": "buffer_gate", **(settings or {"buffer_ratio": 1.0})}
    return {"id": "shop", "version": 1, "flow_control": flow_control}


def _ask(question: str, *given: Any) -> Any:
    answer = getattr(import_module("twinflow.flow.release"), question)(*given)
    assert answer.status == "answered", answer.issues
    return answer


def _release_date(*steps: Data, ratio: float = 1.0, calendar: Data | None = None) -> str:
    """Release date of an order due in 60 h."""
    waiting = order("WO-1", "2026-10-07", *steps, status="planned")
    shop = snapshot(waiting, machines=MACHINES, calendar=calendar)
    (row,) = _ask("release", shop, _policy(buffer_ratio=ratio)).hold
    return row.release_by


def _buffer_row(due: str, *steps: Data, calendar: Data | None = None, **settings: Any) -> Any:
    shop = snapshot(order("WO-1", due, *steps), machines=MACHINES, calendar=calendar)
    (row,) = _ask("buffer_status", shop, _policy(**settings)).rows
    return row.zone, row.buffer_used, row.buffer_hours, row.hours_to_due


def _vendor(op_id: str, hours: float, after: str) -> Data:
    outside = {"vendor_id": "V-1", "lead_seconds": hours * H}
    return step(op_id, 0, options=[], outside=outside, predecessors=[after])


def _branches(cut: float, press: float, pack: float, **cut_extra: Any) -> tuple[Data, ...]:
    return (
        step("10", cut, "CUT", predecessors=[], **cut_extra),
        step("20", press, "PRESS", predecessors=[]),
        step("30", pack, "PACK", predecessors=["10", "20"]),
    )


def test_the_release_date_follows_the_longest_branch() -> None:
    # 60 - (10 + 2) - 16 h of buffer = 32 h from now
    assert _release_date(*_branches(10, 4, 2)) == "2026-10-06T20:00:00+00:00"


@pytest.mark.parametrize(
    ("cut", "expected"),
    [
        ({}, ("yellow", "0.600", "10.000", "12.000")),  # 12 - 8 = 4 h to spare of 10 h
        (
            {"status": "complete", "qty_complete": 1.0, "qty_remaining": 0.0},
            ("green", "0.200", "10.000", "12.000"),  # 12 - 4 = 8 h to spare of 10 h
        ),
    ],
)
def test_buffer_status_on_a_branched_route(cut: Data, expected: tuple[str, ...]) -> None:
    assert _buffer_row("2026-10-05", *_branches(6, 2, 2, **cut)) == expected


@pytest.mark.parametrize(
    ("vendor_hours", "release_by"),
    [
        (24, "2026-10-06T12:00:00+00:00"),  # 60 - (2 + 24 + 2) - 8 = 24 h
        (1, "2026-10-07T10:00:00+00:00"),  # 60 - (4 + 2) - 8 = 46 h
    ],
)
def test_a_vendor_in_one_branch_moves_the_release_date_only_when_it_rules(
    vendor_hours: float, release_by: str
) -> None:
    route = (
        step("10", 4, "CUT", predecessors=[]),
        step("20", 2, "PRESS", predecessors=[]),
        _vendor("30", vendor_hours, after="20"),
        step("40", 2, "PACK", predecessors=["10", "30"]),
    )
    assert _release_date(*route) == release_by


def test_a_vendor_beside_the_last_plant_step_counts_once() -> None:
    # Step 10 (4 h), then the vendor (24 h) and step 30 (6 h) side by side: 60 - 28 - 10 = 22 h
    route = (
        step("10", 4, "CUT", predecessors=[]),
        _vendor("20", 24, after="10"),
        step("30", 6, "PACK", predecessors=["10"]),
    )
    assert _release_date(*route) == "2026-10-06T10:00:00+00:00"


def _cooled() -> tuple[Data, ...]:
    return step("10", 4, "CUT", wait_seconds=24 * H), step("20", 4, "PACK")


def test_cooling_moves_the_release_date_by_the_clock() -> None:
    # Open 08-16. Step 20 fills Wednesday 12-16, so step 10 ends by Tuesday 12:00 and starts at
    # 08:00. The buffer is 0.25 x 8 = 2 h: Monday 14-16
    release_by = _release_date(*_cooled(), ratio=0.25, calendar=daily_hours(8, 16))
    assert release_by == "2026-10-05T14:00:00+00:00"


def test_cooling_counts_nights_and_closed_hours() -> None:
    # Always open: 60 - (4 + 24 + 4) - 8 = 20 h from now
    assert _release_date(*_cooled()) == "2026-10-06T08:00:00+00:00"


def test_buffer_status_with_cooling() -> None:
    # Monday 12-16 is to spare: 4 h of a 2 h buffer. 4 + 8 + 8 open hours to the due date
    row = _buffer_row("2026-10-07", *_cooled(), calendar=daily_hours(8, 16), buffer_ratio=0.25)
    assert row == ("green", "-1.000", "2.000", "20.000")


@pytest.mark.parametrize(
    ("due", "progress", "expected"),
    [
        # Half done, the whole wait is still to come: 60 - (2 + 24 + 2) = 32 h to spare of 6 h
        (
            "2026-10-07",
            {"status": "in_process", "qty_complete": 0.5, "qty_remaining": 0.5},
            ("green", "-4.333", "6.000", "60.000"),
        ),
        # Finished, as in the plan it holds nothing back: 12 - 2 = 10 h to spare of 6 h
        (
            "2026-10-05",
            {"status": "complete", "qty_complete": 1.0, "qty_remaining": 0.0},
            ("green", "-0.667", "6.000", "12.000"),
        ),
    ],
)
def test_the_wait_is_whole_until_its_step_is_finished(
    due: str, progress: Data, expected: tuple[str, ...]
) -> None:
    route = step("10", 4, "CUT", wait_seconds=24 * H, **progress), step("20", 2, "PACK")
    assert _buffer_row(due, *route) == expected


def test_a_wait_belongs_to_its_own_branch() -> None:
    # Step 10: 2 + 10 + 2 = 14 h. Step 20: 6 + 2 = 8 h. 36 - 14 = 22 h to spare of 10 h
    route = _branches(2, 6, 2, wait_seconds=10 * H)
    assert _buffer_row("2026-10-06", *route) == ("green", "-1.200", "10.000", "36.000")


def test_the_wait_is_not_the_next_center() -> None:
    shop = snapshot(order("WO-1", "2026-10-07", *_cooled()), machines=MACHINES)
    (row,) = _ask("dispatch_list", shop, "CUT", _policy()).rows
    assert (row.step, row.next_center) == ("10", "PACK")


def _one_cancelled() -> tuple[Data, ...]:
    """10 h of live work, with a cancelled step of 5 h and 24 h of cooling between."""
    dropped = step("20", 5, "PRESS", status="cancelled", wait_seconds=24 * H)
    return step("10", 6, "CUT"), dropped, step("30", 4, "PACK")


def test_a_cancelled_step_adds_no_work_and_no_buffer() -> None:
    # 60 - 10 - 10 = 40 h from now
    assert _release_date(*_one_cancelled()) == "2026-10-07T04:00:00+00:00"
    # Due today: 12 - 10 = 2 h to spare of 10 h
    row = _buffer_row("2026-10-05", *_one_cancelled())
    assert row == ("red", "0.800", "10.000", "12.000")


def test_a_cancelled_step_is_not_finished_work_in_the_threat_level() -> None:
    # 2 h to spare of a fixed 5 h: 0.4 left. All live work is left: 1 / 0.4
    shop = snapshot(order("WO-1", "2026-10-05", *_one_cancelled()), machines=MACHINES)
    (row,) = _ask("dispatch_list", shop, "CUT", _policy(shipping_buffer_hours=5)).rows
    assert row.threat_level == "2.500"
