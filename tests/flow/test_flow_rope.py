"""The rope: release tied to the planned drum, worked by hand. The shop is always open.

The drum is MILL. WO-1 is on the floor and takes it for 20 h. WO-2 needs CUT 2 h, MILL 5 h and
PACK 1 h, so the first plan has it at the drum at 20 h. With 4 h of buffer in front of the drum
it is released at 20 - 2 - 4 = 14 h. By its due date it could wait until 96 h.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import AS_OF, Data, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow import (
    Periodic,
    PlanAnswer,
    PolicyError,
    Rush,
    Scenario,
    dispatch_list,
    plan,
    policy_ref,
    react,
    release,
    resolve,
    what_if,
)
from twinflow.flow.answers import PlantClock
from twinflow.scheduling import LockOverride, SplitOverride

MACHINES = {"CUT-1": "CUT", "MILL-1": "MILL", "PACK-1": "PACK"}
FACT = {"fact_ref": "call", "reason": "planner", "hardness": "hard"}


def _policy(drum: str | None = "MILL", *, reschedule: Data | None = None, **flow: Any) -> Data:
    settings = {"release_rule": "rope", "constraint_buffer_hours": 4, **flow}
    return {
        "id": "shop",
        "version": 1,
        "solvers": {"daily": ["edd"], "what_if": ["edd"], "reschedule": ["edd"], "drum": ["edd"]},
        "constraints": {} if drum is None else {"drum_center": drum},
        "reschedule": reschedule or {},
        "flow_control": {name: value for name, value in settings.items() if value is not None},
    }


def _through_the_drum(number: str, due: str | None, **extra: Any) -> Data:
    route = (step("10", 2, "CUT"), step("20", 5, "MILL"), step("30", 1, "PACK"))
    return order(number, due, *route, **{"status": "planned", **extra})


def _shop(*more: Data, **second: Any) -> ErpSnapshot:
    running = order("WO-1", "2026-10-06", step("20", 20, "MILL"))
    waiting = _through_the_drum("WO-2", "2026-10-09", **second)
    return snapshot(running, waiting, *more, machines=MACHINES)


def _off_the_drum() -> Data:
    return order("WO-3", "2026-10-07", step("10", 3, "CUT"), status="planned")


def _starts(answer: PlanAnswer) -> dict[tuple[str, str], float]:
    assert answer.status == "planned", answer.issues
    clock = PlantClock.of(_shop())
    return {(row.order, row.step): clock.seconds(row.start) / 3600 for row in answer.rows}


def _dates(shop: ErpSnapshot, policy: Data, **options: Any) -> dict[str, float | None]:
    answer = release(shop, policy, **options)
    assert answer.status == "answered", answer.issues
    clock = PlantClock.of(shop)
    return {
        row.order: None if row.release_by is None else clock.seconds(row.release_by) / 3600
        for row in (*answer.release, *answer.hold, *answer.blocked)
    }


# --- the policy ----------------------------------------------------------------------------------


def test_the_rope_needs_a_drum() -> None:
    with pytest.raises(PolicyError, match="drum_center_missing"):
        resolve(_policy(drum=None))


def test_the_constraint_buffer_is_left_out_of_the_document_when_it_is_not_set() -> None:
    bare = _policy(release_rule=None, constraint_buffer_hours=None)
    spelled_out = {**bare, "flow_control": {"constraint_buffer_hours": None}}
    assert "flow_control" not in resolve(spelled_out).model_dump(mode="json")
    assert policy_ref(resolve(spelled_out)) == policy_ref(resolve(bare))


@pytest.mark.parametrize("hours", [0, -1, 8784.1, float("nan"), float("inf")])
def test_a_constraint_buffer_outside_its_range_is_refused(hours: float) -> None:
    with pytest.raises(PolicyError, match="constraint_buffer_hours"):
        resolve(_policy(constraint_buffer_hours=hours))


@pytest.mark.parametrize("job", ["plan", "react", "release"])
def test_a_drum_that_the_shop_does_not_have_is_refused_by_name(job: str) -> None:
    policy = _policy(drum="OVEN")
    if job == "plan":
        answer: Any = plan(_shop(), policy)
    elif job == "release":
        answer = release(_shop(), policy)
    else:
        before = plan(_shop(), _policy(release_rule=None))
        events = [Periodic(hours_since_last_plan=1000)]
        answer = react(_shop(), before, events, policy).plan
    assert answer.status == "refused"
    assert "unknown_drum_center" in {issue.code for issue in answer.issues}


# --- the plan ------------------------------------------------------------------------------------


def test_the_second_plan_starts_no_gated_order_before_its_rope_date() -> None:
    shop = _shop(_off_the_drum())
    starts = _starts(plan(shop, _policy()))
    dates = _dates(shop, _policy())
    # WO-3 does not visit the drum: due at 60 h, 3 h of work, 4 h of buffer
    assert dates == {"WO-2": 14.0, "WO-3": 53.0}
    for (number, _), start in starts.items():
        assert start >= (dates.get(number) or 0.0)
    assert starts == {
        ("WO-1", "20"): 0.0,
        ("WO-2", "10"): 14.0,
        ("WO-2", "20"): 20.0,
        ("WO-2", "30"): 25.0,
        ("WO-3", "10"): 53.0,
    }


def test_the_ratio_of_an_order_wins_over_the_constraint_buffer() -> None:
    # 8 h of work at ratio 1: 20 - 2 - 8
    ratios = {"WO-2": 1.0}
    assert _dates(_shop(), _policy(), buffer_ratios=ratios) == {"WO-2": 10.0}
    assert _starts(plan(_shop(), _policy(), buffer_ratios=ratios))["WO-2", "10"] == 10.0


def test_only_orders_at_the_drum_take_the_constraint_buffer_beside_another_one() -> None:
    # WO-3 takes the ratio: 60 - 3 - 3
    dates = _dates(_shop(_off_the_drum()), _policy(buffer_ratio=1.0))
    assert dates == {"WO-2": 14.0, "WO-3": 54.0}


def test_an_order_at_the_drum_needs_no_due_date() -> None:
    shop = snapshot(
        order("WO-1", "2026-10-06", step("20", 20, "MILL")),
        _through_the_drum("WO-2", None),
        machines=MACHINES,
    )
    assert _dates(shop, _policy()) == {"WO-2": 14.0}
    assert _starts(plan(shop, _policy()))["WO-2", "10"] == 14.0


def test_no_buffer_at_all_is_named() -> None:
    policy = _policy(constraint_buffer_hours=None)
    answer = release(_shop(), policy)
    assert answer.status == "refused"
    assert [(i.code, i.record) for i in answer.issues] == [("buffer_ratio_missing", "WO-2")]
    planned = plan(_shop(), policy)
    assert _starts(planned)["WO-2", "10"] == 0.0
    assert ("buffer_ratio_missing", "soft") in {(i.code, i.severity) for i in planned.issues}


def test_a_rush_order_is_never_held() -> None:
    flagged = _shop(rush=True)
    assert _starts(plan(flagged, _policy()))["WO-2", "10"] == 0.0
    before = plan(_shop(), _policy(release_rule=None))
    after = react(_shop(), before, [Rush(order="WO-2")], _policy())
    assert _starts(after.plan)["WO-2", "10"] == 0.0


def test_a_locked_start_is_kept() -> None:
    lock = LockOverride(id="L", operation_id="WO-2:10", start=3 * 3600.0, **FACT)
    assert _starts(plan(_shop(), _policy(), overrides=[lock]))["WO-2", "10"] == 3.0


def test_frozen_steps_do_not_move_and_other_orders_wait_for_the_rope() -> None:
    before = plan(_shop(), _policy(release_rule=None))
    assert _starts(before)["WO-2", "10"] == 0.0
    shop = _shop(_through_the_drum("WO-4", "2026-10-12"))
    policy = _policy(reschedule={"frozen_hours": 1})
    after = react(shop, before, [Periodic(hours_since_last_plan=1000)], policy)
    starts = _starts(after.plan)
    frozen = {place: start for place, start in _starts(before).items() if start < 1}
    assert frozen == {("WO-1", "20"): 0.0, ("WO-2", "10"): 0.0}
    assert {place: starts[place] for place in frozen} == frozen
    assert after.released_from_frozen == ()
    # WO-4 is at the drum after WO-2, at 25 h: 25 - 2 - 4
    assert starts["WO-4", "10"] == 19.0


def test_the_parts_of_a_split_order_share_one_release_date() -> None:
    # Each part takes 2.5 h at the drum. The first one starts at 20 h.
    split = SplitOverride(id="S", job_id="WO-2", fractions=(0.5, 0.5), **FACT)
    starts = _starts(plan(_shop(), _policy(), overrides=[split]))
    first = [start for (number, op), start in starts.items() if number != "WO-1" and "10" in op]
    assert len(first) == 2
    assert min(first) == 14.0
    assert _dates(_shop(), _policy(), overrides=[split]) == {"WO-2": 14.0}


def test_a_scenario_turns_the_rope_on() -> None:
    rope = Scenario(name="rope", changes={"flow_control.release_rule": "rope"})
    answer = what_if(_shop(), _policy(release_rule="at_order"), [rope])
    (result,) = answer.scenarios
    assert _starts(answer.base)["WO-2", "10"] == 0.0
    assert _starts(result.plan)["WO-2", "10"] == 14.0
    assert not result.same_as_base


# --- the release list ----------------------------------------------------------------------------


def test_release_names_the_rule_and_the_reason() -> None:
    answer = release(_shop(), _policy())
    assert answer.source.method == "release/rope"
    assert [(row.order, row.reason) for row in answer.hold] == [("WO-2", "before_release_date")]
    assert answer.hold[0].release_by == "2026-10-06T02:00:00+00:00"
    assert answer.source.run_id == release(_shop(), _policy()).source.run_id


def test_the_protected_flow_preset_asks_for_the_buffer_of_the_plant() -> None:
    assert resolve("protected_flow").flow_control.release_rule == "buffer_gate"
    answer = release(_shop(), "protected_flow")
    assert answer.status == "refused"
    assert [(i.code, i.record) for i in answer.issues] == [("buffer_ratio_missing", "WO-2")]


# --- limits of a question ------------------------------------------------------------------------


@pytest.mark.parametrize("days", [-1, -0.001, float("nan")])
def test_a_horizon_below_zero_is_refused_by_name(days: float) -> None:
    policy = _policy(release_rule="buffer_gate", buffer_ratio=1.0)
    answer = release(_shop(), policy, horizon_days=days)
    assert (answer.status, [i.code for i in answer.issues]) == ("refused", ["horizon_days_invalid"])
    assert release(_shop(), policy, horizon_days=0).status == "answered"


@pytest.mark.parametrize("count", [0, -1])
def test_a_list_of_no_rows_is_refused_by_name(count: int) -> None:
    answer = dispatch_list(_shop(), "MILL", _policy(buffer_ratio=1.0), top_n=count)
    assert (answer.status, [i.code for i in answer.issues]) == ("refused", ["top_n_invalid"])


def test_the_clock_of_these_tests_starts_at_as_of() -> None:
    assert _shop().as_of.isoformat() == AS_OF
