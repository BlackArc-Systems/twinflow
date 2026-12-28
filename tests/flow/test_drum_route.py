"""The drum route: runs when the policy names a center and solvers for it, and only then."""

from __future__ import annotations

from datetime import datetime
from importlib import import_module
from typing import Any

import pytest
from _flow_shop import daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer, StepRef
from twinflow.flow.explain import why_this_order
from twinflow.flow.plan import plan
from twinflow.flow.policy import PRESETS
from twinflow.flow.reschedule import Rush, react
from twinflow.flow.scenarios import Scenario, what_if
from twinflow.scheduling import DRUM_SHARE, solve_with_drum

MACHINES = {"CUT-1": "CUT", "CUT-2": "CUT", "OVEN-1": "OVEN"}


def _shop(**extra: Any) -> ErpSnapshot:
    """Both reach the oven at 13:00. WO-1 bakes 9 h and is due first; WO-2 bakes 1 h."""
    return snapshot(
        order("WO-1", "2026-10-06", step("10", 1, "CUT"), step("20", 9, "OVEN")),
        order("WO-2", "2026-10-07", step("10", 1, "CUT"), step("20", 1, "OVEN")),
        machines=MACHINES,
        **extra,
    )


def _policy(center: str | None, *drum: str) -> dict[str, Any]:
    return {
        "id": "shop",
        "version": 1,
        "solvers": {"daily": ["edd"], "drum": list(drum)},
        "constraints": {"drum_center": center},
    }


def _baked(policy: Any) -> list[str]:
    return [row.order for row in plan(_shop(), policy).rows if row.center == "OVEN"]


def test_the_drum_solver_decides_the_order_at_the_drum() -> None:
    assert _baked(_policy(None, "spt")) == ["WO-1", "WO-2"]
    assert _baked(_policy("OVEN", "lpt")) == ["WO-1", "WO-2"]
    assert _baked(_policy("OVEN", "spt")) == ["WO-2", "WO-1"]


def test_the_method_names_the_drum_and_the_explanation_does_too() -> None:
    policy = _policy("OVEN", "spt")
    answer = plan(_shop(), policy)
    assert answer.source.method == "daily/drum:spt/edd"
    assert plan(_shop(), _policy(None, "spt")).source.method == "daily/edd"
    asked = StepRef(order="WO-1", step="20"), StepRef(order="WO-2", step="20")
    sentences = why_this_order(answer, *asked, policy).sentences
    assert any("OVEN was planned first by spt (solvers.drum)" in sentence for sentence in sentences)


def test_a_drum_plan_keeps_the_frozen_window_of_the_released_plan() -> None:
    released = plan(_shop(), _policy(None, "spt"))
    policy = _policy("OVEN", "spt")

    def baked(**settings: Any) -> list[str]:
        answer = plan(_shop(), {**policy, "reschedule": settings}, previous_plan=released)
        return [row.order for row in answer.rows if row.center == "OVEN"]

    assert baked() == ["WO-2", "WO-1"]
    assert baked(frozen_hours=2) == ["WO-1", "WO-2"]


def _shift_shop(**extra: Any) -> ErpSnapshot:
    """Open 06:00 to 14:00 every day. Cutting takes 1 h and 7 s, and the oven is the drum."""
    cut = 1 + 7 / 3600
    orders = [
        order(f"WO-{n}", f"2026-10-{5 + n:02d}", step("10", cut, "CUT"), step("20", 3, "OVEN"))
        for n in range(1, 7)
    ]
    shop = snapshot(*orders, machines=MACHINES, calendar=daily_hours(6, 14))
    return ErpSnapshot.model_validate(shop.model_dump() | extra)


def _saved(answer: PlanAnswer) -> PlanAnswer:
    """The plan as a caller stores it, in whole seconds."""
    rows = tuple(
        row.model_copy(
            update={
                name: datetime.fromisoformat(getattr(row, name)).replace(microsecond=0).isoformat()
                for name in ("start", "setup_end", "finish")
            }
        )
        for row in answer.rows
    )
    return answer.model_copy(update={"rows": rows})


WHOLE_SECONDS = {**_policy("OVEN", "edd"), "horizon": {"whole_seconds": True}}


def test_a_drum_plan_in_whole_seconds_has_no_parts_of_a_second() -> None:
    released = plan(_shift_shop(as_of="2026-10-05T05:30:00+00:00"), WHOLE_SECONDS)
    assert released.rows and _saved(released).rows == released.rows


@pytest.mark.parametrize("frozen_hours", [0, 48])
@pytest.mark.parametrize("as_of", ["2026-10-05T05:30:00+00:00", "2026-10-05T05:45:00+00:00"])
def test_a_second_drum_plan_without_a_change_moves_nothing(as_of: str, frozen_hours: int) -> None:
    released = _saved(plan(_shift_shop(as_of="2026-10-05T05:30:00+00:00"), WHOLE_SECONDS))
    policy = {**WHOLE_SECONDS, "reschedule": {"frozen_hours": frozen_hours}}
    again = plan(_shift_shop(as_of=as_of), policy, previous_plan=released)
    assert (again.status, again.issues) == ("planned", ())
    assert again.rows == released.rows
    assert again.released_from_frozen == ()


@pytest.mark.parametrize(("center", "solver"), [("OVEN", "edd"), (None, "edd"), (None, "baseline")])
def test_a_frozen_step_that_cannot_keep_its_start_is_named(center: str | None, solver: str) -> None:
    """The cut was planned for 1 h. It runs now and has 5 h left, so the oven cannot start at 13."""
    rules = _policy(center, "edd")
    rules["solvers"]["daily"] = [solver]
    released = plan(_shop(), rules)
    shop = snapshot(
        order(
            "WO-1", "2026-10-06", step("10", 5, "CUT", status="in_process"), step("20", 9, "OVEN")
        ),
        machines=MACHINES,
    )
    policy = {**rules, "reschedule": {"frozen_hours": 48}}
    answer = plan(shop, policy, previous_plan=released)
    assert answer.status == "refused"
    assert (
        "WO-1:20: its start is frozen or locked, and it cannot start then: the work before it, "
        "its machine, its crew or its calendar is not ready"
    ) in {issue.message for issue in answer.issues}


def test_an_unknown_drum_center_is_refused_by_name() -> None:
    answer = plan(_shop(), _policy("KILN", "spt"))
    assert answer.status == "refused"
    assert "unknown_drum_center" in {issue.code for issue in answer.issues}


def test_a_drum_solver_that_cannot_plan_the_shop_is_refused_and_never_replaced() -> None:
    """`ortools` cannot pause work at a shift end; the plan is refused, not made another way."""
    pytest.importorskip("ortools")
    policy = _policy("OVEN", "ortools")
    assert plan(_shop(), policy).source.method == "daily/drum:ortools/edd"
    answer = plan(_shop(calendar=daily_hours(6, 22)), policy)
    assert (answer.status, answer.rows) == ("refused", ())
    assert {"unsupported_feature", "drum_not_scheduled"} <= {i.code for i in answer.issues}


def _preset() -> dict[str, Any]:
    data = PRESETS["optimized_drum"].model_dump(mode="json")
    data["constraints"]["drum_center"] = "OVEN"
    return data


def test_the_preset_uses_the_exact_solver_where_it_can_run() -> None:
    pytest.importorskip("ortools")
    answer = plan(_shop(), _preset())
    assert answer.source.method.startswith("daily/drum:")
    assert "unsupported_feature" not in {issue.code for issue in answer.issues}


def test_the_preset_names_the_stand_in_and_the_refusal_with_shift_calendars() -> None:
    pytest.importorskip("ortools")
    answer = plan(_shop(calendar=daily_hours(6, 22)), _preset())
    # atcs->beam ran; its beam stage found nothing better here, so the first stage is named
    assert (answer.status, answer.source.method) == ("planned", "daily/drum:atcs/edd")
    refusal = "solver ortools does not support feature pause"
    assert refusal in {issue.message for issue in answer.issues}


def test_the_drum_share_of_the_budget_reaches_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []

    def spy(*args: Any, **options: Any) -> Any:
        seen.append(options["drum_share"])
        return solve_with_drum(*args, **options)

    monkeypatch.setattr(import_module("twinflow.flow.plan"), "solve_with_drum", spy)
    policy = _policy("OVEN", "spt")
    assert plan(_shop(), policy).status == "planned"
    policy["solvers"]["drum_share"] = 0.6
    assert plan(_shop(), policy).status == "planned"
    assert seen == [DRUM_SHARE, 0.6]


def test_a_what_if_scenario_can_turn_the_drum_on() -> None:
    base = _policy(None, "spt")
    base["solvers"]["what_if"] = ["edd"]
    drum = Scenario(name="oven first", changes={"constraints.drum_center": "OVEN"})
    answer = what_if(_shop(), base, [drum])
    (result,) = answer.scenarios
    assert answer.base.source.method == "what_if/edd"
    assert result.plan.source.method == "what_if/drum:spt/edd"
    assert not result.same_as_base


def test_the_drum_solvers_count_as_a_change_only_with_a_drum() -> None:
    change = Scenario(name="longest first", changes={"solvers.drum": ["lpt"]})
    with_drum = what_if(_shop(), _policy("OVEN", "spt"), [change])
    without = what_if(_shop(), _policy(None, "spt"), [change])
    assert not with_drum.scenarios[0].same_as_base
    assert without.scenarios[0].same_as_base


@pytest.mark.parametrize("on_rush", ["insert", "replan"])
def test_react_says_that_the_drum_was_not_planned_first(on_rush: str) -> None:
    policy = {**_policy("OVEN", "spt"), "reschedule": {"on_rush": on_rush}}
    released = plan(_shop(), _policy(None, "spt"))
    note = "OVEN was not planned first, because replans and rush inserts skip the drum step"
    answer = react(_shop(), released, [Rush(order="WO-2")], policy)
    assert answer.plan.source.method.startswith("reschedule/")
    assert "drum" not in answer.plan.source.method
    assert note in answer.reason
    policy["constraints"] = {}
    assert note not in react(_shop(), released, [Rush(order="WO-2")], policy).reason
