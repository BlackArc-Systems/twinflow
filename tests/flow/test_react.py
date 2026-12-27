"""`react()`: carries out the decision, then holds the new plan to the stability limits."""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import equal_orders, expedite, order, snapshot, step, three_orders

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan
from twinflow.flow.reschedule import MachineDown, Rush, react

RUSH = Rush(order="WO-9")
DOWN = MachineDown(machine="PRESS-1", minutes=45)


def _policy(solvers: dict[str, Any] | None = None, **reschedule: Any) -> dict[str, Any]:
    return {
        "id": "shop",
        "version": 1,
        "solvers": {"daily": ["edd"], **(solvers or {})},
        "reschedule": reschedule,
    }


def _with_rush(due: str = "2026-10-05", **extra: Any) -> ErpSnapshot:
    """The three orders plus rush order WO-9, 2 h, due today."""
    shop = three_orders(**extra)
    rush = snapshot(order("WO-9", due, step("10", 2), rush=True)).production_orders
    return shop.model_copy(update={"production_orders": (*shop.production_orders, *rush)})


def _released() -> PlanAnswer:
    """WO-3 at noon, WO-2 at 18:00, WO-1 at 02:00."""
    return plan(three_orders(), _policy())


def _sequence(answer: PlanAnswer) -> list[str]:
    return [row.order for row in answer.rows]


def test_an_ignored_event_returns_the_released_plan() -> None:
    released = _released()
    answer = react(three_orders(), released, [DOWN], _policy(on_machine_down="ignore"))
    assert (answer.outcome, answer.plan, answer.churn_percent) == ("unchanged", released, None)
    assert "reschedule.on_machine_down = ignore" in answer.reason


def test_a_rush_is_inserted_into_the_released_order() -> None:
    answer = react(_with_rush(), _released(), [RUSH], _policy())
    assert answer.outcome == "new_plan"
    assert answer.plan.source.method == "reschedule/rush_insert"
    without = [number for number in _sequence(answer.plan) if number != "WO-9"]
    assert without == ["WO-3", "WO-2", "WO-1"]
    assert "WO-9" in _sequence(answer.plan)


def test_a_replan_uses_the_reschedule_solvers() -> None:
    policy = _policy({"reschedule": ["edd"]}, on_rush="replan")
    answer = react(_with_rush(), _released(), [RUSH], policy)
    assert answer.plan.source.method == "reschedule/edd"
    assert len(answer.plan.rows) == 4


def test_a_rush_order_must_be_in_the_snapshot() -> None:
    answer = react(three_orders(), _released(), [RUSH], _policy())
    assert (answer.outcome, answer.plan.status) == ("refused", "refused")
    (issue,) = answer.plan.issues
    assert (issue.code, issue.record) == ("rush_order_not_in_snapshot", "WO-9")


def test_the_frozen_window_keeps_the_first_order_in_place() -> None:
    def first(**settings: Any) -> str:
        policy = _policy({"reschedule": ["edd"]}, on_rush="replan", **settings)
        return react(_with_rush("2026-10-04"), _released(), [RUSH], policy).plan.rows[0].order

    assert first() == "WO-9"
    assert first(frozen_hours=1) == "WO-3"


def test_churn_is_the_engines_share_of_moved_steps() -> None:
    # EDD puts the overdue rush first, so all three released steps start 2 h later
    policy = _policy({"reschedule": ["edd"]}, on_rush="replan")
    answer = react(_with_rush("2026-10-04"), _released(), [RUSH], policy)
    assert answer.churn_percent == "100.000"
    loose = _policy({"reschedule": ["edd"]}, on_rush="replan", frozen_tolerance_minutes=120)
    assert react(_with_rush("2026-10-04"), _released(), [RUSH], loose).churn_percent == "0.000"


@pytest.mark.parametrize(
    ("settings", "outcome"),
    [
        ({"max_churn_percent": 100}, "new_plan"),
        ({"max_churn_percent": 50}, "needs_approval"),
        ({"max_churn_percent": 50, "over_limit": "keep_previous"}, "kept_previous"),
    ],
)
def test_a_plan_over_the_churn_limit(settings: dict[str, Any], outcome: str) -> None:
    released = _released()
    policy = _policy({"reschedule": ["edd"]}, on_rush="replan", **settings)
    answer = react(_with_rush("2026-10-04"), released, [RUSH], policy)
    assert answer.outcome == outcome
    assert (answer.plan == released) == (outcome == "kept_previous")
    assert ("reschedule.max_churn_percent = 50" in answer.reason) == (outcome != "new_plan")


def test_times_of_the_released_plan_are_read_from_the_new_as_of() -> None:
    # one hour later WO-3 is done; WO-2 was planned for 18:00, which is now 5 h away
    later = three_orders(as_of="2026-10-05T13:00:00+00:00")
    done = later.production_orders[2]
    finished = done.model_copy(update={"status": "complete"})
    shop = later.model_copy(update={"production_orders": (*later.production_orders[:2], finished)})
    policy = _policy({"reschedule": ["edd"]}, frozen_hours=6)
    answer = react(shop, _released(), [DOWN], policy)
    starts = {row.order: row.start for row in answer.plan.rows}
    assert starts["WO-2"] == "2026-10-05T18:00:00+00:00"


def test_frozen_work_on_a_machine_that_is_gone_moves_to_another() -> None:
    presses = {"PRESS-1": "PRESS", "PRESS-2": "PRESS"}
    orders = [
        order("WO-1", "2026-10-06", step("10", 4)),
        order("WO-2", "2026-10-06", step("10", 4)),
    ]
    before = snapshot(*orders, machines=presses)
    released = plan(before, _policy())
    down = before.model_copy(
        update={
            "machines": tuple(
                machine.model_copy(update={"active": machine.id != "PRESS-1"})
                for machine in before.machines
            )
        }
    )
    policy = _policy({"reschedule": ["edd"]}, frozen_hours=2)
    answer = react(down, released, [DOWN], policy)
    assert {row.machine for row in answer.plan.rows} == {"PRESS-2"}


def test_a_released_step_frees_the_later_frozen_steps_and_both_are_named() -> None:
    machines = {"PRESS-1": "PRESS", "PRESS-2": "PRESS", "PACK-1": "PACK"}
    steps = step("10", 1), step("20", 1, "PACK")
    before = snapshot(order("WO-1", "2026-10-06", *steps), machines=machines)
    released = plan(before, _policy())
    gone = next(row.machine for row in released.rows if row.step == "10")
    down = before.model_copy(
        update={
            "machines": tuple(
                machine.model_copy(update={"active": machine.id != gone})
                for machine in before.machines
            )
        }
    )
    policy = _policy({"reschedule": ["edd"]}, frozen_hours=4)
    answer = react(down, released, [MachineDown(machine=gone, minutes=45)], policy)
    assert answer.outcome == "new_plan"
    freed = [(step.order, step.step) for step in answer.released_from_frozen]
    assert freed == [("WO-1", "10"), ("WO-1", "20")]


def test_frozen_work_that_should_have_started_can_still_be_planned() -> None:
    later = three_orders(as_of="2026-10-05T13:00:00+00:00")
    policy = _policy({"reschedule": ["edd"]}, frozen_hours=2)
    answer = react(later, _released(), [DOWN], policy)
    assert answer.outcome == "new_plan"
    assert answer.plan.rows[0].start == "2026-10-05T13:00:00+00:00"


@pytest.mark.parametrize(("weight", "winner"), [(0.0, "WO-9"), (1_000_000.0, "WO-3")])
def test_churn_weight_can_keep_the_released_order(weight: float, winner: str) -> None:
    solvers = {"reschedule": ["edd", "reschedule"]}
    policy = _policy(solvers, on_rush="replan", churn_weight=weight)
    policy["objective"] = {
        "goal": {"mode": "weighted_sum", "terms": [{"kind": "max_lateness", "weight": 1.0}]}
    }
    answer = react(_with_rush("2026-10-04"), _released(), [RUSH], policy)
    assert answer.plan.rows[0].order == winner


@pytest.mark.parametrize("frozen_hours", [0, 1])
def test_times_with_fractions_of_a_second_do_not_count_as_moved(frozen_hours: float) -> None:
    sevenths = [order(f"WO-{n}", f"2026-10-0{n}", step("10", 1 / 7)) for n in range(5, 9)]
    released = plan(snapshot(*sevenths), _policy())
    stored = PlanAnswer.model_validate_json(released.model_dump_json())
    policy = _policy({"reschedule": ["edd"]}, frozen_hours=frozen_hours)
    answer = react(snapshot(*sevenths), stored, [DOWN], policy)
    assert (answer.outcome, answer.churn_percent) == ("new_plan", "0.000")


@pytest.mark.parametrize(("tier", "first"), [(4, "WO-3"), (1, "WO-1")])
def test_an_expedite_acts_in_the_new_plan(tier: int, first: str) -> None:
    policy = _policy({"reschedule": ["wspt"]})
    policy["objective"] = {"expedite_tier": tier}
    released = plan(equal_orders(), policy)
    answer = react(equal_orders(), released, [DOWN], policy, overrides=[expedite("WO-3")])
    assert answer.plan.rows[0].order == first


def test_overrides_without_a_new_plan_are_said_to_be_unused() -> None:
    policy = _policy(on_machine_down="ignore")
    released = plan(equal_orders(), policy)
    answer = react(equal_orders(), released, [DOWN], policy, overrides=[expedite("WO-3")])
    assert answer.outcome == "unchanged"
    assert answer.reason.endswith("so the overrides were not applied.")
