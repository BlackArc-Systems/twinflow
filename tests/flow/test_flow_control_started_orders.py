"""Edge rules of flow control: steps side by side, rush orders, last waits and started orders.

`AS_OF` is Monday 2026-10-05 at noon, and every machine is always open. 10 h of work due on
2026-10-07 (60 h) with ratio 1 is released at 60 - 20 = 40 h: 2026-10-07 at 04:00.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest
from _flow_shop import AS_OF, Data, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan
from twinflow.flow.reschedule import Periodic, react
from twinflow.flow.scenarios import what_if
from twinflow.scheduling import LockOverride

DUE = "2026-10-07"
AT_40_H = "2026-10-07T04:00:00+00:00"


def _policy(rule: str | None = "buffer_gate", **sections: Any) -> dict[str, Any]:
    """`rule` None is the policy of today, without the section."""
    solvers = {job: ["edd"] for job in ("daily", "what_if", "reschedule")}
    policy = {"id": "shop", "version": 1, "solvers": solvers, **sections}
    if rule is not None:
        policy["flow_control"] = {"release_rule": rule, "buffer_ratio": 1.0}
    return policy


def _planned(number: str, due: str, *steps: Data, **extra: Any) -> Data:
    return order(number, due, *steps, status="planned", **extra)


def _starts(answer: PlanAnswer) -> dict[tuple[str, str], str]:
    assert answer.status == "planned", answer.issues
    return {(row.order, row.step): row.start for row in answer.rows}


def test_each_step_that_can_start_is_on_the_list_of_its_center() -> None:
    route = (
        step("10", 6, "CUT", predecessors=[]),
        step("20", 2, "PRESS", predecessors=[]),
        step("30", 2, "PACK", predecessors=["10", "20"]),
    )
    machines = {"CUT-1": "CUT", "PRESS-1": "PRESS", "PACK-1": "PACK"}
    shop = snapshot(order("WO-1", DUE, *route), machines=machines)
    dispatch_list = import_module("twinflow.flow.release").dispatch_list
    listed = {
        center: [(row.order, row.step) for row in dispatch_list(shop, center, _policy()).rows]
        for center in ("CUT", "PRESS", "PACK")
    }
    assert listed == {"CUT": [("WO-1", "10")], "PRESS": [("WO-1", "20")], "PACK": []}


@pytest.mark.parametrize("job", ["plan", "react", "what_if"])
def test_no_job_holds_an_order_with_the_rush_flag(job: str) -> None:
    """WO-9 (2 h, due in 36 h) would wait until 32 h. No event names it."""
    rush = _planned("WO-9", "2026-10-06", step("10", 2), rush=True)
    shop = snapshot(_planned("WO-1", DUE, step("10", 10)), rush)
    if job == "plan":
        answer = plan(shop, _policy())
    elif job == "what_if":
        answer = what_if(shop, _policy(), []).base
    else:
        old_plan = Periodic(hours_since_last_plan=1000)
        answer = react(shop, plan(shop, _policy(None)), [old_plan], _policy()).plan
    assert _starts(answer) == {("WO-9", "10"): AS_OF, ("WO-1", "10"): AT_40_H}


def test_at_order_releases_an_order_due_after_the_calendars_end() -> None:
    # Calendars run 4 x 1 day, and the end of 10-12 is 7.5 days from now
    shop = snapshot(_planned("WO-1", "2026-10-12", step("10", 4)))
    policy = _policy("at_order", horizon={"days": 1})
    answer = import_module("twinflow.flow.release").release(shop, policy)
    assert (answer.hold, answer.blocked) == ((), ())
    assert [(r.order, r.release_by, r.reason) for r in answer.release] == [
        ("WO-1", None, "at_order")
    ]
    named = [(i.record, i.severity) for i in answer.issues if i.code == "due_after_calendar"]
    assert named == [("WO-1", "soft")]


def test_the_wait_after_the_last_step_does_not_count() -> None:
    # With the 24 h of cooling the release date would be 16 h from now
    shop = snapshot(_planned("WO-1", DUE, step("10", 10, wait_seconds=24 * 3600.0)))
    (row,) = import_module("twinflow.flow.release").release(shop, _policy()).hold
    assert row.release_by == AT_40_H
    answer = plan(shop, _policy())
    assert _starts(answer) == {("WO-1", "10"): AT_40_H}
    assert answer.late_orders == ()


def _two_steps(**first: Any) -> ErpSnapshot:
    return snapshot(_planned("WO-1", DUE, step("10", 5, **first), step("20", 5)))


@pytest.mark.parametrize(
    ("kept", "first", "second"),
    [
        ("running", AS_OF, "2026-10-05T17:00:00+00:00"),
        ("frozen", AS_OF, "2026-10-05T17:00:00+00:00"),
        ("locked", "2026-10-05T17:00:00+00:00", "2026-10-05T22:00:00+00:00"),  # at 5 h
    ],
)
def test_the_gate_does_not_hold_the_later_steps_of_a_started_order(
    kept: str, first: str, second: str
) -> None:
    shop, options, policy = _two_steps(), {}, _policy()
    if kept == "running":
        shop = _two_steps(status="in_process", current_machine_id="PRESS-1")
    elif kept == "frozen":
        policy = _policy(reschedule={"frozen_hours": 1})
        options = {"previous_plan": plan(shop, _policy(None))}
    else:
        lock = LockOverride(
            id="LOCK-1",
            fact_ref="call",
            reason="the customer comes to watch",
            hardness="hard",
            operation_id="WO-1:10",
            machine_id="PRESS-1",
            start=5 * 3600.0,
        )
        options = {"overrides": [lock]}
    answer = plan(shop, policy, **options)
    assert _starts(answer) == {("WO-1", "10"): first, ("WO-1", "20"): second}
