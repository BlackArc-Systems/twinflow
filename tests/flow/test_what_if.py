"""`rush_options()`: overtime, push or decline, worked by hand.

One press, open 12:00 to 16:00 every day, from Monday 2026-10-05 12:00. WO-1 and WO-2 need 4 h
each and are due on Tuesday. Without the rush order WO-1 runs on Monday and WO-2 on Tuesday, so
both are on time. WO-9 is the rush order: 4 h, due on Monday. It takes Monday, so WO-1 moves to
Tuesday and WO-2 to Wednesday, a day late.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import Data, daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow import Decline, OvertimeShift, PushOrders, RushAnswer, rush_options
from twinflow.flow.policy import PolicyError

EDD: Data = {"id": "shop", "version": 1, "solvers": {"what_if": ["edd"]}}
MONDAY, TUESDAY, WEDNESDAY = "2026-10-05", "2026-10-06", "2026-10-07"
DECLINE = Decline(name="decline")


def _shop(*more: Data, **extra: Any) -> ErpSnapshot:
    return snapshot(
        order("WO-1", TUESDAY, step("10", 4)),
        order("WO-2", TUESDAY, step("10", 4)),
        *(more or (order("WO-9", MONDAY, step("10", 4), rush=True),)),
        calendar=daily_hours(12, 16),
        **extra,
    )


def _shift(first: int, last: int, day: str = MONDAY, price: float = 1.5) -> OvertimeShift:
    window = {"start_minute": first * 60, "end_minute": last * 60, "cost_multiplier": price}
    return OvertimeShift.model_validate(
        {"name": "overtime", "center": "PRESS", "day": day, "window": window}
    )


def _push(*orders: str, until: str = f"{WEDNESDAY}T12:00:00+00:00") -> PushOrders:
    return PushOrders.model_validate({"name": "push", "orders": orders, "until": until})


def _ask(*options: Any, shop: ErpSnapshot | None = None, **extra: Any) -> RushAnswer:
    given = {"policy": EDD, "constraint_center": "PRESS", **extra}
    return rush_options(shop or _shop(), "WO-9", options, **given)


def _delta(answer: RushAnswer) -> dict[str, str | None]:
    (result,) = answer.options
    assert result.delta is not None, result.plan.issues
    return result.delta.model_dump()


def _starts(answer: RushAnswer) -> dict[str, str]:
    (result,) = answer.options
    return {row.order: row.start[5:16] for row in result.plan.rows}


def test_the_base_is_the_shop_without_the_rush_order() -> None:
    answer = _ask(DECLINE)
    assert answer.status == "answered"
    assert answer.base is not None and answer.base_figures is not None
    assert [row.order for row in answer.base.rows] == ["WO-1", "WO-2"]
    assert answer.base_figures.model_dump() == {
        "late_jobs": "0",
        "on_time_percent": "100.000",
        "overtime_hours": "0.000",
        "overtime_pay_hours": "0.000",
        "constraint_hours": "8.000",
    }


def test_an_overtime_shift_that_covers_the_rush_order_keeps_everyone_on_time() -> None:
    # WO-9 on Monday from 12:00, WO-1 in the shift from 16:00 to 20:00, WO-2 on Tuesday.
    answer = _ask(_shift(16, 20))
    assert _starts(answer) == {"WO-9": "10-05T12:00", "WO-1": "10-05T16:00", "WO-2": "10-06T12:00"}
    assert _delta(answer) == {
        "late_jobs": "0",
        "on_time_percent": "0.000",
        "overtime_hours": "4.000",
        "overtime_pay_hours": "6.000",
        "constraint_hours": "4.000",
    }
    (result,) = answer.options
    assert (result.turned_late, result.rush_finish) == ((), "2026-10-05T16:00:00+00:00")


def test_a_shift_that_is_too_short_still_leaves_one_order_late() -> None:
    # 2 h of WO-1 on Monday evening and 2 h on Tuesday, so WO-2 ends on Wednesday.
    answer = _ask(_shift(16, 18))
    (result,) = answer.options
    assert result.turned_late == ("WO-2",)
    assert _delta(answer) == {
        "late_jobs": "1",
        "on_time_percent": "-33.333",
        "overtime_hours": "2.000",
        "overtime_pay_hours": "3.000",
        "constraint_hours": "4.000",
    }


def test_only_the_overtime_that_the_plan_works_in_counts() -> None:
    # 12 h of work after Monday 12:00: 4 in hours, 5 in the shift, 3 on Tuesday.
    assert _delta(_ask(_shift(16, 21)))["overtime_hours"] == "5.000"
    assert _delta(_ask(_shift(16, 20, "2026-10-09")))["overtime_hours"] == "0.000"


def test_a_pushed_order_is_the_one_that_turns_late() -> None:
    # WO-1 may not start before Wednesday 12:00, so WO-2 gets Tuesday and WO-1 ends a day late.
    answer = _ask(_push("WO-1"))
    assert _starts(answer) == {"WO-9": "10-05T12:00", "WO-2": "10-06T12:00", "WO-1": "10-07T12:00"}
    (result,) = answer.options
    assert result.turned_late == ("WO-1",)
    assert _delta(answer) == {
        "late_jobs": "1",
        "on_time_percent": "-33.333",
        "overtime_hours": "0.000",
        "overtime_pay_hours": "0.000",
        "constraint_hours": "4.000",
    }


def test_decline_changes_nothing_and_wins_no_hours() -> None:
    answer = _ask(DECLINE)
    (result,) = answer.options
    assert result.plan == answer.base
    assert (result.rush_finish, result.turned_late) == (None, ())
    assert set(_delta(answer).values()) == {"0", "0.000"}


def test_a_rush_order_that_is_itself_late_is_named() -> None:
    # 8 h of work due on Monday: it ends on Tuesday, and both others follow it.
    shop = _shop(order("WO-9", MONDAY, step("10", 8), rush=True))
    (result,) = _ask(_shift(16, 17, "2026-10-09"), shop=shop).options
    assert result.rush_finish == "2026-10-06T16:00:00+00:00"
    assert result.turned_late == ("WO-1", "WO-2", "WO-9")


def test_three_options_are_compared_with_one_base_in_the_order_given() -> None:
    answer = _ask(_push("WO-1"), DECLINE, _shift(16, 20))
    assert [(r.name, len(r.turned_late)) for r in answer.options] == [
        ("push", 1),
        ("decline", 0),
        ("overtime", 0),
    ]
    assert answer.source.method == "rush_options"
    assert answer.source.run_id == _ask(_push("WO-1"), DECLINE, _shift(16, 20)).source.run_id
    assert answer.source.run_id != _ask(_push("WO-2"), DECLINE, _shift(16, 20)).source.run_id


def test_nothing_is_saved() -> None:
    shop = _shop()
    before = shop.model_dump_json()
    first = _ask(_shift(16, 20), _push("WO-1"), DECLINE, shop=shop)
    assert shop.model_dump_json() == before
    again = _ask(_shift(16, 20), _push("WO-1"), DECLINE, shop=shop)
    assert again.model_dump_json() == first.model_dump_json()


def test_the_new_shift_adds_to_overtime_that_is_there_already() -> None:
    """The date keeps its weekday overtime, and a machine with its own overtime gets the shift."""
    window = {"start_minute": 960, "end_minute": 1080, "cost_multiplier": 1.5}  # 16:00 to 18:00
    weekly = {"week": [{"weekday": 0, "windows": [window]}], "exceptions": []}
    data = _shop().model_dump(mode="json")
    data["machines"][0]["overtime"] = weekly
    shop = ErpSnapshot.model_validate(data)
    answer = _ask(_shift(18, 20, price=2.0), shop=shop)
    # Base: Monday to 18:00, 2 h of it overtime. With both windows open: to 20:00.
    assert answer.base_figures is not None
    assert answer.base_figures.overtime_hours == "2.000"
    delta = _delta(answer)
    assert (delta["overtime_hours"], delta["overtime_pay_hours"]) == ("2.000", "4.000")


def test_without_a_constraint_center_there_are_no_throughput_hours() -> None:
    assert _delta(_ask(_shift(16, 20), constraint_center=None))["constraint_hours"] is None


def test_a_declined_order_gives_its_material_back() -> None:
    # 5 pieces in stock and none bought. WO-9 is due first, so it takes them from WO-1.
    lineage = {"table": "Row", "key": ["1"]}
    need = {"item_id": "bracket", "qty_required": 5, "qty_issued": 0, "lineage": lineage}
    shop = snapshot(
        order("WO-1", TUESDAY, step("10", 4), materials=[need]),
        order("WO-9", MONDAY, step("10", 4), rush=True, materials=[need]),
        inventory=[{"item_id": "bracket", "qty_available": 5, "lineage": lineage}],
    )
    held = {**EDD, "horizon": {"shortage": "hold"}}
    answer = _ask(_shift(16, 20), shop=shop, policy=held)
    assert answer.base is not None
    assert [row.order for row in answer.base.rows] == ["WO-1"]
    assert list(_starts(answer)) == ["WO-9"]


@pytest.mark.parametrize(
    ("option", "found"),
    [
        (_push("WO-7"), ("order_not_found", "WO-7")),
        (_push("WO-9"), ("rush_pushed", "WO-9")),
        (_push("WO-1", until=f"{MONDAY}T12:00:00+00:00"), ("push_in_past", "push")),
        (_shift(16, 20).model_copy(update={"center": "SAW"}), ("center_not_found", "SAW")),
    ],
)
def test_an_option_that_cannot_be_true_is_refused_by_name(
    option: Any, found: tuple[str, str]
) -> None:
    answer = _ask(option)
    assert (answer.status, answer.base, answer.options) == ("refused", None, ())
    assert [(issue.code, issue.record) for issue in answer.issues] == [found]


def test_a_shift_needs_overtime_to_be_on() -> None:
    answer = _ask(_shift(16, 20), policy={**EDD, "constraints": {"overtime": False}})
    assert [issue.code for issue in answer.issues] == ["overtime_off"]


@pytest.mark.parametrize(
    ("rush", "code"),
    [
        (order("WO-8", MONDAY, step("10", 4)), "order_not_found"),
        (order("WO-9", MONDAY, step("10", 4, status="complete"), step("20", 1)), "rush_not_new"),
        (order("WO-9", MONDAY, step("10", 4), hold=True), "rush_not_new"),
        (order("WO-9", MONDAY, step("10", 4), status="closed"), "rush_not_new"),
    ],
)
def test_only_a_new_order_can_be_asked_about(rush: Data, code: str) -> None:
    answer = _ask(DECLINE, shop=_shop(rush))
    assert [issue.code for issue in answer.issues] == [code]


def test_at_most_three_options_each_with_its_own_name() -> None:
    with pytest.raises(PolicyError, match="at most 3"):
        _ask(*(Decline(name=f"no {n}") for n in range(4)))
    with pytest.raises(PolicyError, match="own name"):
        _ask(DECLINE, DECLINE)
