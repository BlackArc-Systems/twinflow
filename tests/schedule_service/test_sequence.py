"""`sequence`: the dispatch list of one work center, checked against hand calculations."""

from __future__ import annotations

from decimal import ROUND_UP, localcontext
from typing import Any

import pytest
from _schedule_rows import MONDAY, Row, center, order, single_step_orders, step

from twinflow.schedule_service import sequence


def _request(**changes: Any) -> Row:
    """Three jobs waiting at WC-1. Hours of work: WO-1 2, WO-2 4, WO-3 1."""
    jobs = single_step_orders(
        ("WO-1", "120", "2026-01-09"), ("WO-2", "240", "2026-01-07"), ("WO-3", "60", "2026-01-08")
    )
    for row, released in zip(
        jobs["work_orders"], ("2026-01-01", "2026-01-02", "2026-01-03"), strict=True
    ):
        row["start"] = released
    return {
        "as_of": MONDAY,
        "center": "WC-1",
        "rule": "edd",
        "work_centers": [center()],
        **jobs,
        **changes,
    }


def _numbers(answer: Any) -> list[str]:
    return [row.work_order for row in answer.rows]


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("edd", ["WO-2", "WO-3", "WO-1"]),
        ("spt", ["WO-3", "WO-1", "WO-2"]),
        ("fifo", ["WO-1", "WO-2", "WO-3"]),
        # Due at the end of the due day: 112 h / 2 h = 56, 64 / 4 = 16, 88 / 1 = 88.
        ("critical_ratio", ["WO-2", "WO-1", "WO-3"]),
    ],
)
def test_each_rule_orders_the_queue(rule: str, expected: list[str]) -> None:
    assert _numbers(sequence(_request(rule=rule))) == expected


def test_critical_ratio_values_are_shown_only_for_that_rule() -> None:
    ratios = sequence(_request(rule="critical_ratio")).model_dump(mode="json")["rows"]
    assert [row["critical_ratio"] for row in ratios] == ["16.0000", "56.0000", "88.0000"]
    assert [row.critical_ratio for row in sequence(_request()).rows] == [None, None, None]


def test_row_shape_and_decimal_strings() -> None:
    row = sequence(_request()).model_dump(mode="json")["rows"][0]
    assert row == {
        "work_order": "WO-2",
        "step": "RST-WO-2",
        "due": "2026-01-07",
        "hours": "4.0000",
        "critical_ratio": None,
    }


def test_critical_ratio_counts_the_work_after_this_step() -> None:
    # 112 h left; 2 h here plus 5 h at the next center = 16.
    answer = sequence(
        _request(
            rule="critical_ratio",
            work_centers=[center(), center("WC-2")],
            routing_steps=[
                step("RST-1", "RTG-1", "10", "120"),
                step("RST-2", "RTG-1", "20", "300", center="WC-2"),
            ],
            work_orders=[order("WO-1", "RTG-1", "2026-01-09")],
        )
    )
    assert str(answer.rows[0].critical_ratio) == "16.0000"


def test_overdue_critical_ratio_is_negative_and_first() -> None:
    jobs = single_step_orders(("WO-1", "60", "2026-01-05"), ("WO-2", "60", "2026-01-03"))
    answer = sequence(_request(rule="critical_ratio", **jobs))
    assert _numbers(answer) == ["WO-2", "WO-1"]
    # Due 2026-01-04 00:00 is 32 h before Monday 08:00; 1 h of work.
    assert str(answer.rows[0].critical_ratio) == "-32.0000"


def test_no_work_left_has_no_ratio_and_goes_last() -> None:
    jobs = single_step_orders(("WO-1", "0", "2026-01-05"), ("WO-2", "60", "2026-02-20"))
    answer = sequence(_request(rule="critical_ratio", **jobs))
    assert [(r.work_order, r.critical_ratio is None) for r in answer.rows] == [
        ("WO-2", False),
        ("WO-1", True),
    ]


@pytest.mark.parametrize("rule", ["edd", "spt", "fifo", "critical_ratio"])
def test_ties_break_by_work_order_number_read_as_a_number(rule: str) -> None:
    jobs = single_step_orders(
        *((wo, "60", "2026-01-09") for wo in ("WO-10", "WO-9", "WO-100")), start="2026-01-02"
    )
    assert _numbers(sequence(_request(rule=rule, **jobs))) == ["WO-9", "WO-10", "WO-100"]


def test_efficiency_and_setup_change_the_hours() -> None:
    # (30 setup + 2 x 105 run) minutes = 4 h of standard work; at 80 percent it takes 5 h.
    answer = sequence(
        _request(
            work_centers=[center(efficiency="80")],
            routing_steps=[step("RST-1", "RTG-1", "10", "105", setup_minutes="30")],
            work_orders=[order("WO-1", "RTG-1", "2026-01-09", open_quantity="200")],
        )
    )
    assert str(answer.rows[0].hours) == "5.0000"


def test_steps_that_cannot_start_yet_are_listed_with_the_reason() -> None:
    answer = sequence(
        _request(
            routing_steps=[
                step("RST-1", "RTG-1", "10", "60"),
                step("RST-2", "RTG-1", "20", "60"),
            ],
            work_orders=[
                order("WO-1", "RTG-1", "2026-01-09"),
                order("WO-2", "RTG-1", "2026-01-09", completed_steps=["RST-1"]),
                order("WO-3", "RTG-1", "2026-01-09", start="2026-01-06"),
            ],
        )
    )
    assert [(r.work_order, r.step) for r in answer.rows] == [("WO-1", "RST-1"), ("WO-2", "RST-2")]
    assert [(n.work_order, n.step, n.reason) for n in answer.not_ready] == [
        ("WO-1", "RST-2", "waits for step RST-1"),
        ("WO-3", "RST-1", "work order starts 2026-01-06"),
        ("WO-3", "RST-2", "waits for step RST-1"),
    ]


def test_a_far_future_placeholder_due_date_is_accepted() -> None:
    jobs = single_step_orders(("WO-1", "60", "9999-12-31"))
    assert sequence(_request(**jobs)).rows[0].due.isoformat() == "9999-12-31"


def test_the_callers_decimal_settings_do_not_change_the_answer() -> None:
    request = _request(rule="critical_ratio", work_centers=[center(efficiency="87.5")])
    expected = sequence(request)
    with localcontext(prec=2, rounding=ROUND_UP):
        assert sequence(request) == expected


def test_source_block() -> None:
    import twinflow

    source = sequence(_request(rule="spt")).source
    assert (source.engine, source.version) == ("twinflow", twinflow.__version__)
    assert source.method == "sequence/spt"
    assert source.as_of.isoformat() == MONDAY
    assert source.run_id.startswith("sch-") and len(source.run_id) == 20
