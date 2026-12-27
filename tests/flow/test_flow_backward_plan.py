"""Backward plans: work as late as its due date allows, and the orders that cannot wait.

Policy: `flow_control.loading = "backward_then_forward"`, with the rule of `solvers.daily`. An
order that would have to start before the plan (or before its own release date) is planned forward
in the gaps that the others leave, and `moved_forward` names it with the start it needed. Nothing
is placed in the past.
"""

from __future__ import annotations

from _rows_shop import (
    backward,
    by_order,
    center,
    closed,
    forward,
    late,
    moved,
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

BREAKS = [("08:00", "12:00"), ("13:00", "17:00")]


# --- the stage 1 cases, with the same times -------------------------------------------------


def test_backward_works_back_from_the_end_of_the_due_day() -> None:
    # RST-2: 3 h that end at 16:00. The 1 h move ends at 13:00, so RST-1 ends at 12:00.
    answer = backward(
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "120", move_minutes="60"),
            step("RST-2", "RTG-1", 20, "180", center="WC-2"),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-07")],
    )
    assert placed(answer) == {
        ("WO-1", "RST-1"): ("01-07 10:00", "01-07 12:00"),
        ("WO-1", "RST-2"): ("01-07 13:00", "01-07 16:00"),
    }
    assert (late(answer), moved(answer)) == ([], [])


def test_backward_crosses_nights_and_closed_days() -> None:
    # 10 h: 8 h on Thursday, Wednesday is closed, so 2 h on Tuesday from 14:00.
    answer = backward(
        capacity_exceptions=[closed("2026-01-07")],
        **single_step_orders(("WO-1", "600", "2026-01-08")),
    )
    assert by_order(answer)["WO-1"] == ("01-06 14:00", "01-08 16:00")


def test_backward_sequence_reads_in_rule_order() -> None:
    same_day = single_step_orders(("WO-1", "300", "2026-01-06"), ("WO-2", "60", "2026-01-06"))
    # spt: the 1 h job first, then 5 h that end at 16:00.
    assert by_order(backward("spt", **same_day)) == {
        "WO-2": ("01-06 10:00", "01-06 11:00"),
        "WO-1": ("01-06 11:00", "01-06 16:00"),
    }
    # edd: a tie, so the lower number goes first.
    assert by_order(backward("edd", **same_day)) == {
        "WO-1": ("01-06 10:00", "01-06 15:00"),
        "WO-2": ("01-06 15:00", "01-06 16:00"),
    }


def test_backward_uses_two_machines_and_efficiency() -> None:
    # 4 h / 0.8 = 5 h, on one machine each.
    jobs = single_step_orders(("WO-1", "240", "2026-01-06"), ("WO-2", "240", "2026-01-06"))
    answer = backward(work_centers=[center(machines=2, efficiency="80")], **jobs)
    assert by_order(answer) == {
        "WO-1": ("01-06 11:00", "01-06 16:00"),
        "WO-2": ("01-06 11:00", "01-06 16:00"),
    }


def test_an_order_that_had_to_start_in_the_past_is_moved_forward_and_reported() -> None:
    # 10 h due Monday: 8 h on Monday, so 2 h on Sunday from 14:00. The plan starts Monday 08:00.
    answer = backward(**single_step_orders(("WO-1", "600", "2026-01-05")))
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-06 10:00")
    assert moved(answer) == [("WO-1", "2026-01-04T14:00:00+00:00")]
    assert late(answer) == ["WO-1"]


def test_backward_respects_the_release_date() -> None:
    # 10 h due Wednesday needs Tuesday 14:00, and the order is released on Wednesday.
    jobs = single_step_orders(("WO-1", "600", "2026-01-07"), start="2026-01-07")
    answer = backward(**jobs)
    assert by_order(answer)["WO-1"] == ("01-07 08:00", "01-08 10:00")
    assert moved(answer) == [("WO-1", "2026-01-06T14:00:00+00:00")]
    assert late(answer) == ["WO-1"]


def test_a_moved_order_works_around_orders_already_placed() -> None:
    # WO-2 keeps Monday 10:00 to 16:00. WO-1 (due Sunday) needs 3 h, but the gap before WO-2
    # is 2 h and work is never split around another order, so it goes to Tuesday.
    jobs = single_step_orders(("WO-1", "180", "2026-01-04"), ("WO-2", "360", "2026-01-05"))
    answer = backward(**jobs)
    assert by_order(answer) == {
        "WO-2": ("01-05 10:00", "01-05 16:00"),
        "WO-1": ("01-06 08:00", "01-06 11:00"),
    }
    assert late(answer) == ["WO-1"]
    # 3 h that end on Sunday at 16:00.
    assert moved(answer) == [("WO-1", "2026-01-04T13:00:00+00:00")]


def test_an_order_overdue_by_years_is_still_planned() -> None:
    answer = backward(**single_step_orders(("WO-1", "60", "2015-01-05")))
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 09:00")
    # The past calendar does not reach 2015, so the start it needed is not known.
    assert moved(answer) == [("WO-1", None)]


# --- breaks, nights and clock changes -------------------------------------------------------


def test_backward_skips_a_break_in_the_shift() -> None:
    # 6 h that end at 17:00: 4 h from 13:00, a break of 1 h, then 2 h from 10:00.
    jobs = single_step_orders(("WO-1", "360", "2026-01-06"))
    answer = backward(work_centers=[center(windows=BREAKS)], **jobs)
    assert by_order(answer)["WO-1"] == ("01-06 10:00", "01-06 17:00")


def test_work_that_fills_the_shift_to_a_break_ends_at_the_break() -> None:
    # RST-2: 4 h from 13:00. RST-1: 1 h that ends when the morning ends, not in the break.
    answer = backward(
        work_centers=[center(windows=BREAKS)],
        routing_steps=[step("RST-1", "RTG-1", 10, "60"), step("RST-2", "RTG-1", 20, "240")],
        work_orders=[order("WO-1", "RTG-1", "2026-01-06")],
    )
    assert placed(answer) == {
        ("WO-1", "RST-1"): ("01-06 11:00", "01-06 12:00"),
        ("WO-1", "RST-2"): ("01-06 13:00", "01-06 17:00"),
    }


def test_a_night_shift_is_cut_at_the_end_of_the_due_day() -> None:
    # Shift 22:00 to 06:00. Due Tuesday means midnight: 2 h from 22:00, 1 h that ends at 06:00.
    jobs = single_step_orders(("WO-1", "180", "2026-01-06"))
    answer = backward(work_centers=[center(day_start="22:00")], **jobs)
    assert by_order(answer)["WO-1"] == ("01-06 05:00", "01-07 00:00")
    assert late(answer) == []


def test_backward_keeps_plant_hours_across_a_clock_change() -> None:
    # Chicago leaves daylight time on Sunday 2026-11-01. 10 h: 8 h that day, 2 h on Saturday.
    answer = backward(
        as_of="2026-10-26T08:00:00",
        timezone="America/Chicago",
        utc_offset="-05:00",
        **single_step_orders(("WO-1", "600", "2026-11-01")),
    )
    (row,) = answer.rows
    assert (row.start, row.finish) == ("2026-10-31T14:00:00-05:00", "2026-11-01T16:00:00-06:00")


# --- routes ---------------------------------------------------------------------------------


def test_each_branch_of_a_route_is_as_late_as_its_own_work_allows() -> None:
    # RST-3 runs 15:00 to 16:00. Both branches end at 15:00: 1 h and 2 h of work.
    answer = backward(
        work_centers=[center(machines=2)],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60"),
            step("RST-2", "RTG-1", 20, "120", predecessors=[]),
            step("RST-3", "RTG-1", 30, "60", predecessors=["RST-1", "RST-2"]),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-07")],
    )
    assert placed(answer) == {
        ("WO-1", "RST-1"): ("01-07 14:00", "01-07 15:00"),
        ("WO-1", "RST-2"): ("01-07 13:00", "01-07 15:00"),
        ("WO-1", "RST-3"): ("01-07 15:00", "01-07 16:00"),
    }


def test_vendor_time_at_the_end_comes_off_the_due_date() -> None:
    # Due at the end of Wednesday, less 24 h at the vendor: the end of Tuesday.
    answer = backward(
        routing_steps=[
            step("RST-1", "RTG-1", 10, "120"),
            step("RST-2", "RTG-1", 20, "0", outside_hours="24"),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-07")],
    )
    assert placed(answer) == {("WO-1", "RST-1"): ("01-06 14:00", "01-06 16:00")}


def test_a_running_step_stays_now_and_the_rest_of_the_route_waits() -> None:
    # RST-1 runs already and has 2 h left. RST-2: 1 h that ends on Wednesday at 16:00.
    answer = backward(
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "120"),
            step("RST-2", "RTG-1", 20, "60", center="WC-2"),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-07", running=["RST-1"])],
    )
    assert placed(answer) == {
        ("WO-1", "RST-1"): ("01-05 08:00", "01-05 10:00"),
        ("WO-1", "RST-2"): ("01-07 15:00", "01-07 16:00"),
    }
    assert moved(answer) == []


# --- ties, missing dates and limits ---------------------------------------------------------


def test_backward_ties_read_the_order_number_as_a_number() -> None:
    jobs = shop_rows(
        **single_step_orders(("WO-10", "60", "2026-01-06"), ("WO-9", "60", "2026-01-06"))
    )
    chosen = policy(backward=True, solvers={"id_order": "number"})
    assert by_order(planned(jobs, chosen)) == {
        "WO-9": ("01-06 14:00", "01-06 15:00"),
        "WO-10": ("01-06 15:00", "01-06 16:00"),
    }


def test_an_order_without_a_due_date_goes_forward_in_the_gaps() -> None:
    # Nothing says how late WO-1 may be. WO-2 keeps Monday 14:00 to 16:00.
    jobs = single_step_orders(("WO-1", "60", None), ("WO-2", "120", "2026-01-05"))
    answer = backward(**jobs)
    assert by_order(answer) == {
        "WO-1": ("01-05 08:00", "01-05 09:00"),
        "WO-2": ("01-05 14:00", "01-05 16:00"),
    }
    assert moved(answer) == []
    assert "no_due_date" in {issue.code for issue in answer.issues}


def test_without_a_past_calendar_the_order_is_still_reported() -> None:
    jobs = shop_rows(**single_step_orders(("WO-1", "600", "2026-01-05")))
    answer = planned(jobs, policy(backward=True, horizon={"look_back_days": 0}))
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-06 10:00")
    assert moved(answer) == [("WO-1", None)]


def test_a_due_date_after_the_calendar_ends_is_refused_by_name() -> None:
    # No calendar runs ten years, so "as late as possible" has no answer.
    jobs = shop_rows(
        **single_step_orders(("WO-1", "60", "2036-01-09"), ("WO-2", "60", "2026-01-09"))
    )
    answer = plan(snapshot_of(jobs), policy(backward=True))
    assert (answer.status, answer.rows) == ("refused", ())
    (found,) = [issue for issue in answer.issues if issue.code == "due_after_calendar"]
    assert (found.severity, found.record) == ("hard", "WO-1")
    assert "WO-1" in found.message and "2036-01-09" in found.message


def test_the_horizon_setting_decides_how_far_a_due_date_may_be() -> None:
    # Calendars run 4 x horizon.days. 14 days reach 56 days: Monday 2026-03-02 at 08:00.
    # The end of 03-01 is inside. The end of 03-02 needs 57 days, so 15 (60 days).
    def answer(due: str, days: int) -> PlanAnswer:
        jobs = shop_rows(**single_step_orders(("WO-1", "60", due)))
        return plan(snapshot_of(jobs), policy(backward=True, horizon={"days": days}))

    assert by_order(answer("2026-03-01", 14)) == {"WO-1": ("03-01 15:00", "03-01 16:00")}
    assert "due_after_calendar" in {i.code for i in answer("2026-03-02", 14).issues}
    assert by_order(answer("2026-03-02", 15)) == {"WO-1": ("03-02 15:00", "03-02 16:00")}


def test_backward_work_that_never_fits_is_refused_with_the_order_number() -> None:
    rows = shop_rows(work_orders=[order("WO-1", "RTG-1", "2026-01-09", open_quantity="1e8")])
    answer = plan(snapshot_of(rows), policy(backward=True))
    assert (answer.status, answer.rows) == ("refused", ())
    codes = {issue.code for issue in answer.issues if "WO-1" in issue.message}
    assert "no_feasible_slot" in codes


# --- the answer -----------------------------------------------------------------------------


def test_the_method_names_the_backward_solver() -> None:
    assert backward().source.method == "daily/latest_finish"


def test_moved_orders_are_in_the_json_only_when_there_are_some() -> None:
    # A released plan goes into the run id of the next one, so an empty list must not show.
    assert "moved_forward" not in forward().model_dump(mode="json")
    answer = backward(**single_step_orders(("WO-1", "600", "2026-01-05")))
    assert answer.model_dump(mode="json")["moved_forward"] == [
        {"order": "WO-1", "needed_start": "2026-01-04T14:00:00+00:00"}
    ]
    assert PlanAnswer.model_validate_json(answer.model_dump_json()).rows == answer.rows


def test_moved_orders_are_listed_by_number() -> None:
    jobs = single_step_orders(
        ("WO-10", "600", "2026-01-05"), ("WO-9", "600", "2026-01-05"), ("WO-1", "60", "2026-01-20")
    )
    rows = shop_rows(**jobs)
    answer = planned(rows, policy(backward=True, solvers={"id_order": "number"}))
    assert [number for number, _ in moved(answer)] == ["WO-9", "WO-10"]
