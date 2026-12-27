"""`what_if()`: each scenario planned the same way as the base, and the differences."""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import order, snapshot, step, three_orders

from twinflow.flow.policy import PolicyError, policy_ref, resolve
from twinflow.flow.scenarios import MAX_SCENARIOS, Scenario, what_if


def _policy(**sections: Any) -> dict[str, Any]:
    return {"id": "shop", "version": 1, "solvers": {"what_if": ["edd"]}, **sections}


def test_a_named_change_is_planned_and_compared_with_the_base() -> None:
    # EDD: WO-3, WO-2, WO-1 ends 18 h after noon. SPT: WO-1 (4 h), WO-3 (6 h), WO-2 (8 h).
    # Lateness against midnight of each due day: EDD max(-6, -22, -42) = -6 h; SPT -2 h.
    shortest = Scenario(name="shortest first", changes={"solvers.what_if": ["spt"]})
    answer = what_if(three_orders(), _policy(), [shortest])
    (result,) = answer.scenarios
    assert answer.base.source.method == "what_if/edd"
    assert (result.name, result.plan.source.method) == ("shortest first", "what_if/spt")
    assert [row.order for row in result.plan.rows] == ["WO-1", "WO-3", "WO-2"]
    assert result.differences["max_lateness"] == "14400.000"
    assert result.differences["makespan"] == "0.000"


def test_a_scenario_may_be_a_full_policy() -> None:
    answer = what_if(three_orders(), _policy(), [Scenario(name="basic", policy="due_date_basic")])
    assert answer.scenarios[0].plan.source.policy == policy_ref(resolve("due_date_basic"))


def test_the_source_names_the_base_policy_and_follows_the_scenarios() -> None:
    def run(tier: int) -> Any:
        change = Scenario(name="tier", changes={"objective.default_tier": tier})
        return what_if(three_orders(), _policy(), [change]).source

    source = run(2)
    assert (source.method, source.policy) == ("what_if", policy_ref(resolve(_policy())))
    assert run(2).run_id == source.run_id != run(4).run_id


def test_a_change_of_overtime_is_visible_in_the_differences() -> None:
    calendar = {
        "id": "DAY",
        "week": [
            {"weekday": d, "windows": [{"start_minute": 720, "end_minute": 960}]} for d in range(7)
        ],
        "exceptions": [],
        "lineage": {"table": "Calendar", "key": ["DAY"]},
    }
    shop = snapshot(order("WO-1", "2026-10-06", step("10", 6)), calendar=calendar)
    windows = [{"start_minute": 960, "end_minute": 1080, "cost_multiplier": 1.5}]
    overtime = {"week": [{"weekday": d, "windows": windows} for d in range(7)], "exceptions": []}
    data = shop.model_dump(mode="json")
    data["machines"][0]["overtime"] = overtime
    without = Scenario(name="no overtime", changes={"constraints.overtime": False})
    answer = what_if(shop.model_validate(data), _policy(), [without])
    # 12:00 to 18:00 with overtime; without it the last 2 h run the next day until 14:00
    assert answer.scenarios[0].differences["makespan"] == "72000.000"


def test_a_refused_scenario_keeps_its_issues_and_has_no_differences() -> None:
    table = {"solvers.what_if": ["atcs"], "solvers.learning": "table"}
    answer = what_if(three_orders(), _policy(), [Scenario(name="learned", changes=table)])
    (result,) = answer.scenarios
    assert (result.plan.status, result.differences) == ("refused", {})
    assert result.plan.issues[0].code == "k_table_missing"


def test_a_change_that_cannot_alter_a_what_if_plan_is_named() -> None:
    change = Scenario(name="daily", changes={"solvers.daily": ["spt"]})
    (result,) = what_if(three_orders(), _policy(), [change]).scenarios
    assert result.same_as_base


def test_a_report_limit_is_a_setting_but_does_not_alter_a_plan() -> None:
    change = Scenario(name="low stock", changes={"alerts.stock": {"low_cover_days": 5}})
    (result,) = what_if(three_orders(), _policy(), [change]).scenarios
    assert result.same_as_base
    assert result.plan.source.policy != policy_ref(resolve(_policy()))


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"solvers.nightly": ["edd"]}, "unknown_setting"),
        ({"overtime": False}, "unknown_setting"),
        ({"horizon.days": 0}, "invalid_policy"),
    ],
)
def test_a_bad_change_is_refused_by_scenario_name(changes: dict[str, Any], code: str) -> None:
    with pytest.raises(PolicyError, match="bad one") as caught:
        what_if(three_orders(), _policy(), [Scenario(name="bad one", changes=changes)])
    assert caught.value.code == code


def test_the_number_of_scenarios_is_capped_and_names_are_unique() -> None:
    many = [Scenario(name=f"S{n}", changes={"horizon.days": 9}) for n in range(MAX_SCENARIOS + 1)]
    with pytest.raises(PolicyError) as caught:
        what_if(three_orders(), _policy(), many)
    assert caught.value.code == "too_many_scenarios"
    with pytest.raises(PolicyError) as caught:
        what_if(three_orders(), _policy(), [many[0], many[0]])
    assert caught.value.code == "duplicate_scenario"


def test_a_scenario_is_a_policy_or_changes_never_both() -> None:
    with pytest.raises(ValueError, match="either"):
        Scenario(name="both", policy="default", changes={"horizon.days": 9})
    with pytest.raises(ValueError, match="either"):
        Scenario(name="neither")
