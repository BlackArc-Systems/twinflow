"""What the flow control settings do to a plan: the loading choice and the release gate.

`AS_OF` is Monday 2026-10-05 at noon, and one press is always open. A due date ends at midnight:
due on 2026-10-05 is 12 h from now, 2026-10-07 is 60 h, and 2026-10-08 is 84 h.
Backward plans need the solver `latest_finish` of T-552.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import AS_OF, Data, order, snapshot, step, three_orders
from pydantic import ValidationError

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan
from twinflow.flow.policy import SchedulingPolicy
from twinflow.flow.scenarios import Scenario, what_if

NOW = AS_OF
BACKWARD = "backward_then_forward"
LOADINGS = ("forward", BACKWARD)
GATE = {"release_rule": "buffer_gate", "buffer_ratio": 1.0}


def _policy(*daily: str, **flow_control: Any) -> dict[str, Any]:
    solvers = {"daily": list(daily or ("edd",))}
    return {"id": "shop", "version": 1, "solvers": solvers, "flow_control": flow_control}


def _planned(number: str, due: str | None, *steps: Data, **extra: Any) -> Data:
    return order(number, due, *steps, **{"status": "planned", **extra})


def _starts(answer: PlanAnswer) -> dict[str, str]:
    """Start of the first step of each order."""
    assert answer.status == "planned", answer.issues
    starts: dict[str, str] = {}
    for row in answer.rows:
        starts[row.order] = min(row.start, starts.get(row.order, row.start))
    return starts


def _late(answer: PlanAnswer) -> list[tuple[str, str]]:
    return [(late.order, late.seconds_late) for late in answer.late_orders]


# --- loading -------------------------------------------------------------------------------------


def _two_orders() -> ErpSnapshot:
    """WO-1: 10 h, can wait 50 h. WO-2: 14 h with 12 h left, so it starts now."""
    return snapshot(
        order("WO-1", "2026-10-07", step("10", 10)), order("WO-2", "2026-10-05", step("10", 14))
    )


FORWARD_STARTS = {"WO-2": NOW, "WO-1": "2026-10-06T02:00:00+00:00"}
BACKWARD_STARTS = {"WO-2": NOW, "WO-1": "2026-10-07T14:00:00+00:00"}


@pytest.mark.parametrize(
    ("loading", "starts"), [("forward", FORWARD_STARTS), (BACKWARD, BACKWARD_STARTS)]
)
def test_the_loading_choice_reaches_the_plan(loading: str, starts: dict[str, str]) -> None:
    assert _starts(plan(_two_orders(), _policy(loading=loading))) == starts


def test_backward_with_the_default_solver_goes_by_due_date() -> None:
    """`baseline` is not a rule, so the backward plan takes its own default, `edd`."""
    policy = {"id": "shop", "version": 1, "flow_control": {"loading": BACKWARD}}
    assert _starts(plan(_two_orders(), policy)) == BACKWARD_STARTS


def test_a_scenario_changes_the_loading() -> None:
    """The base leaves the section out of its document, and the change must still find it."""
    base = {"id": "shop", "version": 1, "solvers": {"daily": ["edd"], "what_if": ["edd"]}}
    late_start = Scenario(name="late start", changes={"flow_control.loading": BACKWARD})
    answer = what_if(_two_orders(), base, [late_start])
    (result,) = answer.scenarios
    assert _starts(answer.base) == FORWARD_STARTS
    assert _starts(result.plan) == BACKWARD_STARTS
    assert not result.same_as_base


@pytest.mark.parametrize("flow_control", [{}, {"loading": "forward"}, {"loading": BACKWARD}])
@pytest.mark.parametrize("slot", ["daily", "drum", "what_if", "reschedule"])
@pytest.mark.parametrize("pipeline", ["latest_finish", "edd->latest_finish"])
def test_loading_is_the_only_way_to_ask_for_a_backward_plan(
    flow_control: dict[str, str], slot: str, pipeline: str
) -> None:
    data = {
        "id": "shop",
        "version": 1,
        "solvers": {slot: [pipeline]},
        "flow_control": flow_control,
    }
    with pytest.raises(ValidationError) as caught:
        SchedulingPolicy.model_validate(data)
    errors = caught.value.errors()
    assert [error["type"] for error in errors] == ["setting_given_twice"]
    assert "flow_control.loading" in errors[0]["msg"]


@pytest.mark.parametrize("daily", [("edd", "spt"), ("atcs->tabu",)])
def test_a_backward_plan_needs_one_rule(daily: tuple[str, ...]) -> None:
    with pytest.raises(ValidationError) as caught:
        SchedulingPolicy.model_validate(_policy(*daily, loading=BACKWARD))
    assert caught.value.errors()[0]["type"] == "loading_unsupported"


# --- the release gate ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("loading", "settings", "start"),
    [
        # 10 h of work, 60 h left, ratio 1: released at 60 - 20 = 40 h
        ("forward", {}, NOW),
        ("forward", GATE, "2026-10-07T04:00:00+00:00"),
        # As late as possible is 50 h, after the release date, so the gate changes nothing
        (BACKWARD, {}, "2026-10-07T14:00:00+00:00"),
        (BACKWARD, GATE, "2026-10-07T14:00:00+00:00"),
    ],
)
def test_no_unreleased_order_starts_before_its_release_date(
    loading: str, settings: dict[str, Any], start: str
) -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    answer = plan(shop, _policy(loading=loading, **settings))
    assert _starts(answer) == {"WO-1": start}
    assert _late(answer) == []


def test_a_backward_plan_does_not_use_the_gap_before_the_release_date() -> None:
    """WO-2 (40 h, due 84 h) keeps 44 to 84 h. WO-1 would then fit at 34 to 44 h.

    WO-1 is released at 40 h, so it goes behind WO-2, 34 h late: the press is taken.
    """
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10)), order("WO-2", "2026-10-08", step("10", 40))
    )
    free = plan(shop, _policy(loading=BACKWARD))
    assert _starts(free) == {
        "WO-1": "2026-10-06T22:00:00+00:00",
        "WO-2": "2026-10-07T08:00:00+00:00",
    }
    gated = plan(shop, _policy(loading=BACKWARD, **GATE))
    assert _starts(gated) == {
        "WO-1": "2026-10-09T00:00:00+00:00",
        "WO-2": "2026-10-07T08:00:00+00:00",
    }
    assert _late(gated) == [("WO-1", "122400.000")]


@pytest.mark.parametrize("status", ["released", "in_process"])
@pytest.mark.parametrize("loading", LOADINGS)
def test_released_work_is_not_touched(status: str, loading: str) -> None:
    shop = snapshot(order("WO-1", "2026-10-07", step("10", 10), status=status))
    free, gated = (plan(shop, _policy(loading=loading, **given)) for given in ({}, GATE))
    assert gated.rows == free.rows


def test_a_running_step_goes_on() -> None:
    running = step("10", 10, status="in_process", current_machine_id="PRESS-1")
    shop = snapshot(order("WO-1", "2026-10-07", running, status="in_process"))
    assert _starts(plan(shop, _policy(**GATE))) == {"WO-1": NOW}


@pytest.mark.parametrize(
    ("busy_hours", "start", "late"),
    [
        # WO-1 is released at 40 h with a buffer of 10 h, and WO-2 holds the press until:
        (45, "2026-10-07T09:00:00+00:00", []),  # 45 h: ends at 55 h, on time
        (50, "2026-10-07T14:00:00+00:00", []),  # 50 h: ends at 60 h, just on time
        (55, "2026-10-07T19:00:00+00:00", [("WO-1", "18000.000")]),  # 65 h: 5 h late
    ],
)
def test_the_gate_makes_an_order_late_only_when_the_queue_is_longer_than_its_buffer(
    busy_hours: float, start: str, late: list[tuple[str, str]]
) -> None:
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10)),
        order("WO-2", "2026-10-31", step("10", busy_hours)),
    )
    assert _starts(plan(shop, _policy()))["WO-1"] == NOW
    answer = plan(shop, _policy(**GATE))
    assert _starts(answer) == {"WO-1": start, "WO-2": NOW}
    assert _late(answer) == late


def _queued() -> ErpSnapshot:
    """Two steps of 5 h with 36 h of queue between them, due in 60 h."""
    route = step("10", 5), step("20", 5, queue_seconds=36 * 3600.0)
    return snapshot(_planned("WO-1", "2026-10-07", *route))


@pytest.mark.parametrize("constraints", [{}, {"queue_time": True}, {"queue_time": False}])
def test_a_gated_plan_leaves_queue_time_out(constraints: dict[str, bool]) -> None:
    """The buffer covers waiting. Released at 40 h, ends at 50 h; with the queue it is 86 h."""
    answer = plan(_queued(), {**_policy(**GATE), "constraints": constraints})
    assert _starts(answer) == {"WO-1": "2026-10-07T04:00:00+00:00"}
    assert max(row.finish for row in answer.rows) == "2026-10-07T14:00:00+00:00"
    assert _late(answer) == []


def test_at_order_keeps_queue_time_in_the_plan() -> None:
    # 5 + 36 + 5 = 46 h from now
    answer = plan(_queued(), _policy(release_rule="at_order"))
    assert _starts(answer) == {"WO-1": NOW}
    assert max(row.finish for row in answer.rows) == "2026-10-07T10:00:00+00:00"


def test_an_order_without_a_due_date_is_planned_without_the_gate_and_named() -> None:
    answer = plan(snapshot(_planned("WO-1", None, step("10", 10))), _policy(**GATE))
    assert _starts(answer) == {"WO-1": NOW}
    named = [(i.record, i.severity) for i in answer.issues if i.code == "no_due_date"]
    assert named == [("WO-1", "soft")]


def test_an_order_without_a_ratio_is_planned_without_the_gate_and_named() -> None:
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10)),
        _planned("WO-2", "2026-10-07", step("10", 10)),
    )
    # WO-2 has its own ratio 1, so it starts at 40 h
    policy = _policy(release_rule="buffer_gate")
    answer = plan(shop, policy, buffer_ratios={"WO-2": 1.0})
    assert _starts(answer) == {"WO-1": NOW, "WO-2": "2026-10-07T04:00:00+00:00"}
    named = [(i.record, i.severity) for i in answer.issues if i.code == "buffer_ratio_missing"]
    assert named == [("WO-1", "soft")]


def test_released_orders_need_no_ratio_in_a_plan() -> None:
    answer = plan(three_orders(), _policy(release_rule="buffer_gate"))
    assert _starts(answer) == _starts(plan(three_orders(), _policy()))
    assert "buffer_ratio_missing" not in {issue.code for issue in answer.issues}


def test_at_order_does_not_gate_the_plan() -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    answer = plan(shop, _policy(release_rule="at_order", buffer_ratio=1.0))
    assert _starts(answer) == {"WO-1": NOW}
