"""Forward plans of the retired stage 1 package, on the flow layer, with the same times.

Each case keeps the input rows and the hand-worked times of `tests/schedule_service/test_plan.py`.
Most of them need no new option, so they already hold on today's engine: they are here to keep
the numbers when the old package goes.
"""

from __future__ import annotations

from decimal import ROUND_UP, localcontext
from typing import Any

import pytest
from _rows_shop import (
    WEEK,
    by_order,
    center,
    closed,
    forward,
    late,
    order,
    placed,
    planned,
    policy,
    shop_rows,
    single_step_orders,
    snapshot_of,
    step,
)

from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan
from twinflow.scheduling import HoldOverride


def _one_job(run: str, **changes: Any) -> PlanAnswer:
    return forward(**single_step_orders(("WO-1", run, "2026-01-09")), **changes)


def _hold(number: str, until: float | None) -> HoldOverride:
    return HoldOverride(
        id="HOLD-1", fact_ref="planner", reason="not now", hardness="hard", job_id=number,
        until=until,
    )  # fmt: skip


def test_forward_loads_one_machine_in_rule_order() -> None:
    jobs = single_step_orders(
        ("WO-1", "120", "2026-01-09"), ("WO-2", "240", "2026-01-07"), ("WO-3", "60", "2026-01-08")
    )
    answer = forward(**jobs)
    # Due order: 4 h from 08:00, then 1 h, then 2 h.
    assert by_order(answer) == {
        "WO-2": ("01-05 08:00", "01-05 12:00"),
        "WO-3": ("01-05 12:00", "01-05 13:00"),
        "WO-1": ("01-05 13:00", "01-05 15:00"),
    }
    # The rows of a machine are in running order.
    assert [row.order for row in answer.rows] == ["WO-2", "WO-3", "WO-1"]
    assert late(answer) == []


def test_row_shape_is_exact() -> None:
    (row,) = forward().model_dump(mode="json")["rows"]
    assert row == {
        "order": "WO-1",
        "step": "RST-1",
        "center": "WC-1",
        "machine": "WC-1/1",
        "start": "2026-01-05T08:00:00+00:00",
        "setup_end": "2026-01-05T08:00:00+00:00",
        "finish": "2026-01-05T10:00:00+00:00",
    }


def test_work_longer_than_a_shift_stops_overnight() -> None:
    # 10 h: 8 h on Monday, 2 h on Tuesday.
    assert by_order(_one_job("600"))["WO-1"] == ("01-05 08:00", "01-06 10:00")


def test_closed_day_is_skipped() -> None:
    answer = _one_job("600", capacity_exceptions=[closed("2026-01-06")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-07 10:00")


def test_short_day_gives_only_its_hours() -> None:
    # 8 h Monday + 1 h Tuesday + 1 h Wednesday.
    answer = _one_job("600", capacity_exceptions=[closed("2026-01-06", "1")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-07 09:00")


def test_work_stops_for_a_break_in_the_shift() -> None:
    # 6 h: 08:00 to 12:00, a break of 1 h, then 13:00 to 15:00.
    breaks = center(windows=[("08:00", "12:00"), ("13:00", "17:00")])
    answer = _one_job("360", work_centers=[breaks])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 15:00")


def test_working_days_close_the_weekend_and_an_exception_opens_a_saturday() -> None:
    # 4 h from Friday 14:00: 2 h on Friday, 2 h on the next open day.
    friday = {"as_of": "2026-01-09T14:00:00", "work_centers": [center(working_days=WEEK[:5])]}
    assert by_order(_one_job("240", **friday))["WO-1"] == ("01-09 14:00", "01-12 10:00")
    answer = _one_job("240", capacity_exceptions=[closed("2026-01-10", "4")], **friday)
    assert by_order(answer)["WO-1"] == ("01-09 14:00", "01-10 10:00")


def test_two_shifts_make_a_longer_day() -> None:
    answer = _one_job("600", work_centers=[center(hours="16")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 18:00")


def test_two_machines_run_side_by_side() -> None:
    jobs = single_step_orders(*((f"WO-{n}", "240", "2026-01-09") for n in (1, 2, 3)))
    assert by_order(forward(work_centers=[center(machines=2)], **jobs)) == {
        "WO-1": ("01-05 08:00", "01-05 12:00"),
        "WO-2": ("01-05 08:00", "01-05 12:00"),
        "WO-3": ("01-05 12:00", "01-05 16:00"),
    }


def test_efficiency_below_100_stretches_the_work() -> None:
    # 4 h / 0.8 = 5 h.
    answer = _one_job("240", work_centers=[center(efficiency="80")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 13:00")


def test_critical_ratio_is_measured_again_at_each_decision() -> None:
    # At 08:00 the ratios are WO-1 16/2 = 8, WO-2 40/2 = 20, WO-3 64/3.25 = 19.7: WO-1 runs.
    # At 10:00 WO-2 is 38/2 = 19 and WO-3 62/3.25 = 19.1, so WO-2 has overtaken WO-3.
    jobs = single_step_orders(
        ("WO-1", "120", "2026-01-05"), ("WO-2", "120", "2026-01-06"), ("WO-3", "195", "2026-01-07")
    )
    answer = forward("critical_ratio", **jobs)
    assert [row.order for row in answer.rows] == ["WO-1", "WO-2", "WO-3"]


def test_release_dates_hold_work_back() -> None:
    jobs = single_step_orders(("WO-1", "60", "2026-01-09"), start="2026-01-06")
    assert by_order(forward(**jobs))["WO-1"] == ("01-06 08:00", "01-06 09:00")


def test_a_hold_until_a_time_replaces_the_start_of_the_plan() -> None:
    # Wednesday 10:30 is 2 days and 2.5 h after the start: 172,800 + 9,000 s.
    jobs = shop_rows(**single_step_orders(("WO-1", "60", "2026-01-09")))
    answer = planned(jobs, policy(), overrides=[_hold("WO-1", 181_800.0)])
    assert by_order(answer)["WO-1"] == ("01-07 10:30", "01-07 11:30")


def test_an_order_that_starts_later_does_not_hold_the_machine() -> None:
    # WO-1 may only start Thursday. WO-2 reaches WC-1 on Monday at 09:00 and runs at once.
    answer = forward(
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60"),
            step("RST-2", "RTG-2", 10, "60", center="WC-2"),
            step("RST-3", "RTG-2", 20, "60"),
        ],
        work_orders=[
            order("WO-1", "RTG-1", "2026-01-09", start="2026-01-08"),
            order("WO-2", "RTG-2", "2026-01-20"),
        ],
    )
    assert placed(answer)[("WO-2", "RST-3")] == ("01-05 09:00", "01-05 10:00")
    assert placed(answer)[("WO-1", "RST-1")] == ("01-08 08:00", "01-08 09:00")


def test_completed_steps_are_not_planned() -> None:
    answer = forward(
        routing_steps=[step("RST-1", "RTG-1", 10, "60"), step("RST-2", "RTG-1", 20, "60")],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09", completed_steps=["RST-1"])],
    )
    assert placed(answer) == {("WO-1", "RST-2"): ("01-05 08:00", "01-05 09:00")}


def test_an_order_on_hold_takes_no_time_from_the_others() -> None:
    jobs = shop_rows(
        **single_step_orders(("WO-1", "60", "2026-01-05"), ("WO-2", "60", "2026-01-09"))
    )
    answer = planned(jobs, policy(), overrides=[_hold("WO-1", None)])
    assert by_order(answer) == {"WO-2": ("01-05 08:00", "01-05 09:00")}


def test_an_unused_center_may_have_no_open_hours() -> None:
    spare = center("WC-9", hours="0")
    assert by_order(forward(work_centers=[center(), spare]))["WO-1"][0] == "01-05 08:00"


def test_another_engine_rule_is_found_by_name() -> None:
    jobs = single_step_orders(("WO-1", "60", "2026-01-09"), ("WO-2", "120", "2026-01-09"))
    answer = forward("lpt", **jobs)
    assert [row.order for row in answer.rows] == ["WO-2", "WO-1"]
    assert answer.source.method == "daily/lpt"


def test_a_placeholder_due_date_far_away_does_not_stop_the_plan() -> None:
    # 9999-12-31 is a common "no date yet" value. The day after it does not exist.
    jobs = single_step_orders(("WO-1", "60", "9999-12-31"))
    assert by_order(forward(**jobs))["WO-1"] == ("01-05 08:00", "01-05 09:00")


def test_work_that_never_fits_is_refused_with_the_order_number() -> None:
    # 120 min per 100 x 100,000,000 = 2,000,000 h. No calendar is that long.
    rows = shop_rows(work_orders=[order("WO-1", "RTG-1", "2026-01-09", open_quantity="1e8")])
    answer = plan(snapshot_of(rows), policy())
    assert (answer.status, answer.rows) == ("refused", ())
    assert any(i.severity == "hard" and "WO-1" in i.message for i in answer.issues)


@pytest.mark.parametrize(
    ("no_capacity", "code", "record"),
    [
        ({"hours": "0"}, "calendar_no_working_time", "WC-1"),
        ({"working_days": ()}, "calendar_no_working_time", "WC-1"),
        ({"machines": 0}, "no_option", "WO-1 RST-1"),
    ],
)
def test_a_used_center_without_capacity_is_refused(
    no_capacity: dict[str, Any], code: str, record: str
) -> None:
    answer = plan(snapshot_of(shop_rows(work_centers=[center(**no_capacity)])), policy())
    assert (answer.status, answer.rows) == ("refused", ())
    assert (code, record) in {(issue.code, issue.record) for issue in answer.issues}


def test_an_order_number_used_twice_is_refused() -> None:
    twice = [order("WO-1", "RTG-1", "2026-01-09")] * 2
    answer = plan(snapshot_of(shop_rows(work_orders=twice)), policy())
    assert (answer.status, answer.rows) == ("refused", ())
    assert [(i.code, i.record) for i in answer.issues] == [("duplicate_key", "WO-1")]


def test_the_callers_decimal_settings_do_not_change_the_plan() -> None:
    rows = shop_rows(work_centers=[center(efficiency="87.5")])
    expected = planned(rows, policy()).model_dump_json()
    with localcontext(prec=2, rounding=ROUND_UP):
        assert planned(rows, policy()).model_dump_json() == expected
