"""`plan`: finite capacity, forward and backward, checked against hand calculations."""

from __future__ import annotations

from typing import Any

from _schedule_rows import (
    by_order,
    center,
    closed,
    order,
    placed,
    plan_rows,
    single_step_orders,
    step,
)

from twinflow.schedule_service import plan


def _one_job(run: str, due: str = "2026-01-09", **changes: Any) -> Any:
    return plan(plan_rows(**single_step_orders(("WO-1", run, due)), **changes))


# --- forward --------------------------------------------------------------------------------


def test_forward_loads_one_machine_in_rule_order() -> None:
    jobs = single_step_orders(
        ("WO-1", "120", "2026-01-09"), ("WO-2", "240", "2026-01-07"), ("WO-3", "60", "2026-01-08")
    )
    answer = plan(plan_rows(**jobs))
    assert by_order(answer) == {
        "WO-2": ("01-05 08:00", "01-05 12:00"),
        "WO-3": ("01-05 12:00", "01-05 13:00"),
        "WO-1": ("01-05 13:00", "01-05 15:00"),
    }
    assert [str(row.sequence) for row in answer.rows] == ["1", "2", "3"]
    assert answer.late == ()
    assert answer.moved_forward == ()


def test_row_shape_is_exact() -> None:
    assert plan(plan_rows()).model_dump(mode="json")["rows"] == [
        {
            "work_order": "WO-1",
            "step": "RST-1",
            "center": "WC-1",
            "sequence": "1",
            "planned_start": "2026-01-05T08:00:00",
            "planned_finish": "2026-01-05T10:00:00",
        }
    ]


def test_work_longer_than_a_shift_stops_overnight() -> None:
    assert by_order(_one_job("600"))["WO-1"] == ("01-05 08:00", "01-06 10:00")


def test_closed_day_is_skipped() -> None:
    answer = _one_job("600", capacity_exceptions=[closed("CAPX-1", "2026-01-06")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-07 10:00")


def test_short_day_gives_only_its_hours() -> None:
    answer = _one_job("600", capacity_exceptions=[closed("CAPX-1", "2026-01-06", "1")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-07 09:00")


def test_working_days_close_the_weekend_and_an_exception_opens_a_saturday() -> None:
    week = ["mon", "tue", "wed", "thu", "fri"]
    friday = {"as_of": "2026-01-09T14:00:00", "work_centers": [center(working_days=week)]}
    assert by_order(_one_job("240", **friday))["WO-1"] == ("01-09 14:00", "01-12 10:00")
    overtime = [closed("CAPX-1", "2026-01-10", "4")]
    answer = _one_job("240", capacity_exceptions=overtime, **friday)
    assert by_order(answer)["WO-1"] == ("01-09 14:00", "01-10 10:00")


def test_two_shifts_make_a_longer_day() -> None:
    answer = _one_job("600", work_centers=[center(shifts_per_day="2")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 18:00")


def test_two_machines_run_side_by_side() -> None:
    jobs = single_step_orders(*((f"WO-{n}", "240", "2026-01-09") for n in (1, 2, 3)))
    answer = plan(plan_rows(work_centers=[center(machines="2")], **jobs))
    assert by_order(answer) == {
        "WO-1": ("01-05 08:00", "01-05 12:00"),
        "WO-2": ("01-05 08:00", "01-05 12:00"),
        "WO-3": ("01-05 12:00", "01-05 16:00"),
    }


def test_efficiency_below_100_stretches_the_work() -> None:
    answer = _one_job("240", work_centers=[center(efficiency="80")])
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 13:00")


def test_part_seconds_round_up() -> None:
    # 100 minutes at 90 percent is 6,666.67 seconds, planned as 6,667 = 1:51:07.
    answer = _one_job("100", work_centers=[center(efficiency="90")])
    assert answer.rows[0].planned_finish.isoformat() == "2026-01-05T09:51:07"


def test_next_step_waits_for_wait_and_move_time() -> None:
    rows = plan_rows(
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", "10", "60", wait_minutes="30", move_minutes="15"),
            step("RST-2", "RTG-1", "20", "60", center="WC-2", queue_minutes="60"),
        ],
    )
    assert placed(plan(rows))[("WO-1", "RST-2")] == ("01-05 09:45", "01-05 10:45")
    with_queue = plan({**rows, "include_queue_time": True})
    assert placed(with_queue)[("WO-1", "RST-2")] == ("01-05 10:45", "01-05 11:45")


def test_named_predecessors_let_steps_run_in_parallel() -> None:
    answer = plan(
        plan_rows(
            work_centers=[center(machines="2")],
            routing_steps=[
                step("RST-1", "RTG-1", "10", "60"),
                step("RST-2", "RTG-1", "20", "120", predecessors=[]),
                step("RST-3", "RTG-1", "30", "60", predecessors=["RST-1", "RST-2"]),
            ],
        )
    )
    times = placed(answer)
    assert times[("WO-1", "RST-2")] == ("01-05 08:00", "01-05 10:00")
    assert times[("WO-1", "RST-3")] == ("01-05 10:00", "01-05 11:00")


def test_critical_ratio_is_measured_again_at_each_decision() -> None:
    # At 08:00 the ratios are WO-1 16/2 = 8, WO-2 40/2 = 20, WO-3 64/3.25 = 19.7: WO-1 runs.
    # At 10:00 WO-2 is 38/2 = 19 and WO-3 62/3.25 = 19.1, so WO-2 has overtaken WO-3.
    jobs = single_step_orders(
        ("WO-1", "120", "2026-01-05"), ("WO-2", "120", "2026-01-06"), ("WO-3", "195", "2026-01-07")
    )
    answer = plan(plan_rows(rule="critical_ratio", **jobs))
    assert [row.work_order for row in answer.rows] == ["WO-1", "WO-2", "WO-3"]


def test_start_dates_hold_work_back() -> None:
    jobs = single_step_orders(("WO-1", "60", "2026-01-09"), start="2026-01-06")
    assert by_order(plan(plan_rows(**jobs)))["WO-1"] == ("01-06 08:00", "01-06 09:00")
    answer = _one_job("60", start="2026-01-07T10:30:00")
    assert by_order(answer)["WO-1"] == ("01-07 10:30", "01-07 11:30")


def test_an_order_that_starts_later_does_not_hold_the_machine() -> None:
    # WO-1 may only start Thursday. WO-2 reaches WC-1 on Monday at 09:00 and runs at once.
    answer = plan(
        plan_rows(
            work_centers=[center(), center("WC-2")],
            routing_steps=[
                step("RST-1", "RTG-1", "10", "60"),
                step("RST-2", "RTG-2", "10", "60", center="WC-2"),
                step("RST-3", "RTG-2", "20", "60"),
            ],
            work_orders=[
                order("WO-1", "RTG-1", "2026-01-09", start="2026-01-08"),
                order("WO-2", "RTG-2", "2026-01-20"),
            ],
        )
    )
    assert placed(answer)[("WO-2", "RST-3")] == ("01-05 09:00", "01-05 10:00")
    assert placed(answer)[("WO-1", "RST-1")] == ("01-08 08:00", "01-08 09:00")


def test_completed_steps_are_not_planned() -> None:
    rows = plan_rows(
        routing_steps=[step("RST-1", "RTG-1", "10", "60"), step("RST-2", "RTG-1", "20", "60")],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09", completed_steps=["RST-1"])],
    )
    assert placed(plan(rows)) == {("WO-1", "RST-2"): ("01-05 08:00", "01-05 09:00")}


def test_only_the_named_work_orders_are_planned() -> None:
    jobs = single_step_orders(("WO-1", "60", "2026-01-05"), ("WO-2", "60", "2026-01-09"))
    answer = plan(plan_rows(only_work_orders=["WO-2"], **jobs))
    assert by_order(answer) == {"WO-2": ("01-05 08:00", "01-05 09:00")}


def test_late_work_orders_are_listed() -> None:
    jobs = single_step_orders(("WO-2", "480", "2026-01-05"), ("WO-1", "60", "2026-01-05"))
    answer = plan(
        plan_rows(
            rule="fifo",
            **{
                **jobs,
                "work_orders": [
                    {**row, "start": day}
                    for row, day in zip(
                        jobs["work_orders"], ("2026-01-02", "2026-01-03"), strict=True
                    )
                ],
            },
        )
    )
    assert by_order(answer)["WO-1"] == ("01-06 08:00", "01-06 09:00")
    assert answer.late == ("WO-1",)


# --- backward -------------------------------------------------------------------------------


def _backward(**changes: Any) -> Any:
    return plan(plan_rows(direction="backward", **changes))


def test_backward_works_back_from_the_end_of_the_due_day() -> None:
    answer = _backward(
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", "10", "120", move_minutes="60"),
            step("RST-2", "RTG-1", "20", "180", center="WC-2"),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-07")],
    )
    assert placed(answer) == {
        ("WO-1", "RST-1"): ("01-07 10:00", "01-07 12:00"),
        ("WO-1", "RST-2"): ("01-07 13:00", "01-07 16:00"),
    }
    assert (answer.late, answer.moved_forward) == ((), ())


def test_backward_crosses_nights_and_closed_days() -> None:
    changes = single_step_orders(("WO-1", "600", "2026-01-08"))
    answer = _backward(capacity_exceptions=[closed("CAPX-1", "2026-01-07")], **changes)
    assert by_order(answer)["WO-1"] == ("01-06 14:00", "01-08 16:00")


def test_backward_sequence_reads_in_rule_order() -> None:
    same_day = single_step_orders(("WO-1", "300", "2026-01-06"), ("WO-2", "60", "2026-01-06"))
    assert by_order(_backward(rule="spt", **same_day)) == {
        "WO-2": ("01-06 10:00", "01-06 11:00"),
        "WO-1": ("01-06 11:00", "01-06 16:00"),
    }
    # A tie: the lower work order number goes first.
    assert by_order(_backward(rule="edd", **same_day)) == {
        "WO-1": ("01-06 10:00", "01-06 15:00"),
        "WO-2": ("01-06 15:00", "01-06 16:00"),
    }


def test_backward_uses_two_machines_and_efficiency() -> None:
    jobs = single_step_orders(("WO-1", "240", "2026-01-06"), ("WO-2", "240", "2026-01-06"))
    answer = _backward(work_centers=[center(machines="2", efficiency="80")], **jobs)
    assert by_order(answer) == {
        "WO-1": ("01-06 11:00", "01-06 16:00"),
        "WO-2": ("01-06 11:00", "01-06 16:00"),
    }


def test_backward_that_would_start_in_the_past_is_moved_forward_and_reported() -> None:
    # 10 h of work due Monday: it had to start Sunday 14:00. The plan starts Monday 08:00.
    answer = _backward(**single_step_orders(("WO-1", "600", "2026-01-05")))
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-06 10:00")
    assert [(m.work_order, m.needed_start.isoformat()) for m in answer.moved_forward] == [
        ("WO-1", "2026-01-04T14:00:00")
    ]
    assert answer.late == ("WO-1",)


def test_backward_respects_the_work_order_start_date() -> None:
    jobs = single_step_orders(("WO-1", "600", "2026-01-07"), start="2026-01-07")
    answer = _backward(**jobs)
    assert by_order(answer)["WO-1"] == ("01-07 08:00", "01-08 10:00")
    assert [m.needed_start.isoformat() for m in answer.moved_forward] == ["2026-01-06T14:00:00"]
    assert answer.late == ("WO-1",)


def test_a_moved_order_works_around_orders_already_placed() -> None:
    # WO-2 keeps Monday 10:00 to 16:00. WO-1 (due Sunday) needs 3 h, but the gap before WO-2
    # is 2 h and work is never split around another order, so it goes to Tuesday.
    jobs = single_step_orders(("WO-1", "180", "2026-01-04"), ("WO-2", "360", "2026-01-05"))
    answer = _backward(**jobs)
    assert by_order(answer) == {
        "WO-2": ("01-05 10:00", "01-05 16:00"),
        "WO-1": ("01-06 08:00", "01-06 11:00"),
    }
    assert answer.late == ("WO-1",)
    assert [m.work_order for m in answer.moved_forward] == ["WO-1"]


def test_an_order_overdue_by_years_is_still_planned() -> None:
    answer = _backward(**single_step_orders(("WO-1", "60", "2015-01-05")))
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 09:00")
    assert [m.needed_start for m in answer.moved_forward] == [None]
