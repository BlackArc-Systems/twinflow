"""The declared drum: its rows, the rope release and the load warning, worked by hand.

H is one hour. The shop has a saw (CUT), a drum with one machine (MILL, machine M1) and a
finish center (PACK).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import pytest

from twinflow.scheduling import (
    BufferRatioMissing,
    BufferSettings,
    DrumSlot,
    FlowJob,
    FlowStep,
    Schedule,
    SolveRequest,
    UnknownDrum,
    apply_overrides,
    center_loads,
    drum_slots,
    release_date,
    rope_date,
    solve_with_drum,
    verify,
)

H = 3600.0
DAYS = tuple(((24 * day + 8) * H, (24 * day + 16) * H) for day in range(5))
"""Open 08:00 to 16:00 on five days."""


def _op(op_id: str, machine: str, center: str, hours: float, *after: str) -> dict[str, Any]:
    time = {"fixed_seconds": hours * H, "unit_seconds": 0.0, "preference_cost": 0.0}
    return {
        "id": op_id,
        "work_center_id": center,
        "quantity": 1.0,
        "options": [{"machine_id": machine} | time],
        "predecessors": [{"operation_id": before} for before in after],
    }


def _order(number: str, due_hours: float | None, cut: float, mill: float) -> dict[str, Any]:
    return {
        "id": number,
        "due": None if due_hours is None else due_hours * H,
        "operations": [
            _op(f"{number}:10", "S1", "CUT", cut),
            _op(f"{number}:20", "M1", "MILL", mill, f"{number}:10"),
            _op(f"{number}:30", "P1", "PACK", 1, f"{number}:20"),
        ],
    }


def _request(*orders: dict[str, Any], **extra: Any) -> SolveRequest:
    problem = {
        "id": "shop",
        "jobs": list(orders),
        "machines": [
            {"id": "S1", "work_center_id": "CUT"},
            {"id": "M1", "work_center_id": "MILL"},
            {"id": "P1", "work_center_id": "PACK"},
        ],
        "work_centers": [{"id": "CUT"}, {"id": "MILL"}, {"id": "PACK"}],
    }
    return SolveRequest.model_validate({"schema_version": "2.0", "problem": problem} | extra)


def _plan(request: SolveRequest) -> Schedule:
    result = solve_with_drum(request, "MILL", drum_pipelines=("edd",), rest_pipelines=("edd",))
    chosen = next(c for c in result.candidates if c.id == result.recommended)
    checked = verify(apply_overrides(request), request.overrides, chosen.schedule)
    assert checked.valid, checked.issues
    return chosen.schedule


def _rows(slots: Sequence[DrumSlot]) -> list[tuple[str, float, float, bool]]:
    return [(slot.order, slot.start / H, slot.end / H, slot.kept) for slot in slots]


def _step(step_id: str, hours: float, center: str = "CUT", **extra: Any) -> FlowStep:
    return FlowStep(step_id=step_id, center_id=center, run_seconds=hours * H, **extra)


def _job(*steps: FlowStep, due: float | None = None, ratio: float | None = None) -> FlowJob:
    return FlowJob(job_id="WO-1", due=due, steps=steps, buffer_ratio=ratio)


# --- drum rows -----------------------------------------------------------------------------------


def test_drum_rows_are_the_steps_of_the_declared_center_in_time_order() -> None:
    request = _request(_order("WO-1", 40, 2, 4), _order("WO-2", 20, 1, 3))
    # WO-2 is due first: saw 0-1, drum 1-4. WO-1: saw 1-3, drum 4-8
    slots = drum_slots(request, _plan(request), "MILL")
    assert _rows(slots) == [("WO-2", 1, 4, False), ("WO-1", 4, 8, False)]
    assert [(slot.step, slot.machine) for slot in slots] == [("WO-2:20", "M1"), ("WO-1:20", "M1")]


def test_the_drum_may_be_one_machine() -> None:
    request = _request(_order("WO-1", 40, 2, 4))
    plan = _plan(request)
    assert drum_slots(request, plan, "M1") == drum_slots(request, plan, "MILL")


def test_an_unknown_drum_is_a_named_error() -> None:
    request = _request(_order("WO-1", 40, 2, 4))
    with pytest.raises(UnknownDrum, match="LASER"):
        drum_slots(request, _plan(request), "LASER")


def test_a_frozen_drum_step_does_not_move_for_a_more_urgent_order() -> None:
    first = _request(_order("WO-1", 40, 2, 4))
    before = _plan(first)
    kept = [
        {"operation_id": a.operation_id, "machine_id": a.machine_id, "start": a.start}
        for a in before.assignments
    ]
    again = _request(
        _order("WO-1", 40, 2, 4),
        _order("WO-2", 5, 0.5, 3),
        profile={"frozen_zone": {"until": 3 * H, "tolerance": 0.0}},
        previous_plan={"plan_id": "p1", "problem_digest": "d1", "assignments": kept},
    )
    # frozen: saw 0-2 and drum 2-6 of WO-1. WO-2: saw 2-2.5, drum after 6
    slots = drum_slots(again, _plan(again), "MILL")
    assert _rows(slots) == [("WO-1", 2, 6, True), ("WO-2", 6, 9, False)]


# --- rope release --------------------------------------------------------------------------------


def test_release_is_one_buffer_before_the_drum_slot() -> None:
    # work 4 h x 2 = 8 h of buffer; the drum is the first step: 30 - 8 = 22
    job = _job(_step("10", 4, "MILL"), due=100 * H, ratio=2)
    assert rope_date(job, {"10": 30 * H}, BufferSettings(), 0.0) == pytest.approx(22 * H)


def test_the_work_before_the_drum_comes_off_too_and_the_work_after_it_does_not() -> None:
    job = _job(_step("10", 3), _step("20", 4, "MILL"), _step("30", 5, "PACK"), due=500 * H)
    # buffer 12 h x 0.5 = 6 h of the whole route: 40 - 3 - 6 = 31
    assert rope_date(job, {"20": 40 * H}, BufferSettings(ratio=0.5), 0.0) == pytest.approx(31 * H)


def test_the_buffer_counts_working_time() -> None:
    job = _job(_step("10", 2, calendar=DAYS), _step("20", 2, "MILL", calendar=DAYS))
    # slot on day 2 at 10:00 (58). Saw 08:00-10:00. 4 h of buffer end on day 1 at 12:00 (36)
    assert rope_date(job, {"20": 58 * H}, BufferSettings(ratio=1), 0.0) == pytest.approx(36 * H)


def test_the_buffer_counts_the_hours_of_the_drum_when_nothing_is_before_it() -> None:
    job = _job(_step("10", 4, "MILL", calendar=DAYS))
    # slot on day 1 at 10:00 (34): 2 h that day, 2 h of day 0 before 16:00
    assert rope_date(job, {"10": 34 * H}, BufferSettings(ratio=1), 0.0) == pytest.approx(14 * H)


def test_vendor_time_before_the_drum_comes_off_in_clock_time() -> None:
    vendor = FlowStep(step_id="20", center_id=None, vendor_seconds=24 * H)
    job = _job(_step("10", 1), vendor, _step("30", 3, "MILL"))
    # buffer 4 h: 60 - 24 - 1 - 4 = 31
    assert rope_date(job, {"30": 60 * H}, BufferSettings(ratio=1), 0.0) == pytest.approx(31 * H)


def test_a_branch_that_does_not_feed_the_drum_does_not_count() -> None:
    job = _job(
        _step("10", 2, predecessors=()),
        _step("15", 20, "PACK", predecessors=()),
        _step("20", 3, "MILL", predecessors=("10",)),
        _step("30", 1, "PACK", predecessors=("15", "20")),
    )
    settings = BufferSettings(shipping_buffer_seconds=5 * H)
    assert rope_date(job, {"20": 40 * H}, settings, 0.0) == pytest.approx(33 * H)


def test_with_two_visits_to_the_drum_the_earliest_release_rules() -> None:
    job = _job(_step("10", 2, "MILL"), _step("20", 1), _step("30", 2, "MILL"))
    settings = BufferSettings(shipping_buffer_seconds=5 * H)
    # first visit: 30 - 5 = 25. Second: 31 - 1 - 2 - 5 = 23
    slots = {"10": 30 * H, "30": 31 * H}
    assert rope_date(job, slots, settings, 0.0) == pytest.approx(23 * H)


def test_an_order_without_a_drum_step_follows_its_due_date() -> None:
    job = _job(_step("10", 4), due=40 * H, ratio=1)
    assert rope_date(job, {}, BufferSettings(), 0.0) == release_date(job, BufferSettings(), 0.0)
    assert rope_date(_job(_step("10", 4), ratio=1), {}, BufferSettings(), 0.0) is None


def test_a_release_that_lies_in_the_past_reads_as_in_release_date() -> None:
    job = _job(_step("10", 4, "MILL"), ratio=2)
    assert rope_date(job, {"10": 5 * H}, BufferSettings(), 0.0) == -math.inf


def test_no_buffer_is_a_named_error() -> None:
    with pytest.raises(BufferRatioMissing, match="WO-1"):
        rope_date(_job(_step("10", 4, "MILL")), {"10": 30 * H}, BufferSettings(), 0.0)


# --- load warning --------------------------------------------------------------------------------


def _over(request: SolveRequest, until_hours: float) -> dict[str, tuple[float, bool]]:
    loads = center_loads(request, until_hours * H)
    return {load.center_id: (round(load.share, 6), load.over_limit) for load in loads}


def test_a_center_over_85_percent_gets_a_warning() -> None:
    # 20 h ahead: saw 17.2 / 20 = 86%, drum 17 / 20 = 85% exactly, finish 1 / 20
    request = _request(_order("WO-1", 20, 17.2, 17))
    assert _over(request, 20) == {
        "CUT": (0.86, True),
        "MILL": (0.85, False),
        "PACK": (0.05, False),
    }


def test_work_due_later_does_not_count_and_work_without_a_date_does() -> None:
    request = _request(_order("WO-1", 200, 9, 9), _order("WO-2", None, 5, 2))
    assert _over(request, 10) == {
        "CUT": (0.5, False),
        "MILL": (0.2, False),
        "PACK": (0.1, False),
    }


def test_an_order_on_hold_does_not_count() -> None:
    hold = {
        "kind": "hold",
        "id": "h1",
        "job_id": "WO-1",
        "hardness": "hard",
        "reason": "waits for a drawing",
        "fact_ref": "note-1",
    }
    request = _request(_order("WO-1", 10, 9, 9), _order("WO-2", 10, 1, 1), overrides=[hold])
    assert _over(request, 10)["CUT"] == (0.1, False)
