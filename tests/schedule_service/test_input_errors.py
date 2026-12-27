"""Bad input is refused with the record number and the problem, all problems at once."""

from __future__ import annotations

from typing import Any

import pytest
from _schedule_rows import center, closed, order, plan_rows, step

from twinflow.schedule_service import ScheduleInputError, plan, sequence


def _problems(**changes: Any) -> list[tuple[str, str]]:
    with pytest.raises(ScheduleInputError) as caught:
        plan(plan_rows(**changes))
    return [(problem.record, problem.message) for problem in caught.value.problems]


def _steps(*predecessors: list[str] | None) -> list[dict[str, Any]]:
    return [
        step(f"RST-{n}", "RTG-1", f"{n}0", "60", predecessors=before)
        for n, before in enumerate(predecessors, start=1)
    ]


def test_cyclic_predecessors() -> None:
    [(record, message)] = _problems(routing_steps=_steps(["RST-2"], ["RST-1"]))
    assert record == "RTG-1"
    assert "cycle" in message and "RST-1" in message and "RST-2" in message


def test_missing_predecessor() -> None:
    assert _problems(routing_steps=_steps(None, ["RST-9"])) == [
        ("RST-2", "predecessor RST-9 is not a step of routing RTG-1")
    ]


@pytest.mark.parametrize(
    "zero",
    [{"hours_per_shift": "0"}, {"shifts_per_day": "0"}, {"machines": "0"}] + [{"efficiency": "0"}],
)
def test_zero_capacity(zero: dict[str, str]) -> None:
    [(record, message)] = _problems(work_centers=[center(**zero)])
    assert record == "WC-1"
    assert "no capacity" in message and next(iter(zero)) in message


def test_an_unused_center_may_have_zero_capacity() -> None:
    spare = center("WC-9", hours_per_shift="0")
    assert plan(plan_rows(work_centers=[center(), spare])).rows


def test_missing_due_date() -> None:
    assert _problems(work_orders=[order("WO-7", "RTG-1", None)]) == [  # type: ignore[arg-type]
        ("WO-7", "due date is missing")
    ]


def test_fifo_needs_a_start_date() -> None:
    assert _problems(rule="fifo") == [
        ("WO-1", "start date is missing; rule fifo orders work by it")
    ]


def test_unknown_rule_lists_the_known_ones() -> None:
    assert _problems(rule="magic") == [
        ("rule", "unknown rule 'magic'; known: critical_ratio, edd, fifo, spt")
    ]


def test_unknown_references_are_all_reported_together() -> None:
    assert _problems(
        routing_steps=[step("RST-1", "RTG-1", "10", "60", center="WC-9")],
        work_orders=[
            order("WO-1", "RTG-1", "2026-01-09", completed_steps=["RST-8"]),
            order("WO-2", "RTG-9", "2026-01-09"),
        ],
        capacity_exceptions=[closed("CAPX-1", "2026-01-06", center_number="WC-8")],
        only_work_orders=["WO-1", "WO-2", "WO-5"],
    ) == [
        ("WO-5", "work order is not in work_orders"),
        ("CAPX-1", "work center WC-8 is not in work_centers"),
        ("WO-1", "completed step RST-8 is not a step of routing RTG-1"),
        ("WO-2", "routing RTG-9 has no steps in routing_steps"),
        ("RST-1", "work center WC-9 is not in work_centers"),
    ]


def test_duplicates() -> None:
    twice = [order("WO-1", "RTG-1", "2026-01-09")] * 2
    assert _problems(work_orders=twice) == [("WO-1", "number appears twice in work_orders")]
    same_day = [closed("CAPX-1", "2026-01-06"), closed("CAPX-2", "2026-01-06", "4")]
    assert _problems(capacity_exceptions=same_day) == [
        ("CAPX-2", "work center WC-1 already has an exception on 2026-01-06")
    ]
    same_place = [step("RST-1", "RTG-1", "10", "60"), step("RST-2", "RTG-1", "10", "60")]
    assert _problems(routing_steps=same_place) == [
        ("RST-2", "sequence 10 is already used in routing RTG-1")
    ]


def test_more_than_a_day_of_hours() -> None:
    [(record, message)] = _problems(work_centers=[center(shifts_per_day="4")])
    assert record == "WC-1" and "24" in message


@pytest.mark.parametrize(
    ("changes", "record", "words"),
    [
        ({"work_orders": [order("WO-3", "RTG-1", "2026-01-09", open_quantity=5.0)]}, "WO-3", "str"),
        ({"work_orders": [order("WO-3", "RTG-1", "2026-01-09", open_quantity="0")]}, "WO-3", "0"),
        ({"work_orders": [order("WO-3", "RTG-1", "2026-01-09", colour="red")]}, "WO-3", "colour"),
        ({"routing_steps": [step("RST-4", "RTG-1", "10", "-1")]}, "RST-4", "run_minutes_per_100"),
        ({"work_centers": [center(efficiency="NaN")]}, "WC-1", "efficiency"),
        ({"direction": "sideways"}, "direction", "forward"),
        ({"as_of": "2026-01-05T08:00:00Z"}, "as_of", "timezone"),
        ({"start": "2026-01-01T08:00:00"}, "start", "before as_of"),
    ],
)
def test_bad_fields_name_the_record(changes: dict[str, Any], record: str, words: str) -> None:
    [(found, message)] = _problems(**changes)
    assert found == record
    assert words in message


def test_list_sizes_are_bounded() -> None:
    from twinflow.schedule_service import MAX_OPERATIONS, MAX_WORK_ORDERS

    many = [order(f"WO-{n}", "RTG-1", "2026-01-09") for n in range(MAX_WORK_ORDERS + 1)]
    assert _problems(work_orders=many)[0][0] == "work_orders"
    steps = [step(f"RST-{n}", "RTG-1", str(n), "1") for n in range(1, 101)]
    orders = many[: MAX_OPERATIONS // 100 + 1]
    [(record, message)] = _problems(work_orders=orders, routing_steps=steps)
    assert record == "work_orders" and str(MAX_OPERATIONS) in message.replace(",", "")


def test_work_beyond_the_horizon_is_an_error_not_a_silent_gap() -> None:
    huge = [order("WO-1", "RTG-1", "2026-01-09", open_quantity="100000000")]
    for direction in ("forward", "backward"):
        [(record, message)] = _problems(work_orders=huge, direction=direction)
        assert record == "WO-1" and "WC-1" in message and "days" in message


def test_backward_refuses_a_due_date_beyond_the_horizon() -> None:
    far = [order("WO-1", "RTG-1", "2036-01-09")]
    [(record, message)] = _problems(work_orders=far, direction="backward")
    assert record == "WO-1" and "2036-01-09" in message


def test_sequence_refuses_an_unknown_center() -> None:
    rows = plan_rows(center="WC-7")
    del rows["direction"]
    with pytest.raises(ScheduleInputError, match="WC-7: work center is not in work_centers"):
        sequence(rows)
