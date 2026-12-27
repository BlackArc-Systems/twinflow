"""The drum route: runs when the policy names a center and solvers for it, and only then."""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest
from _flow_shop import order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.plan import plan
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


def test_an_unknown_drum_center_is_refused_by_name() -> None:
    answer = plan(_shop(), _policy("KILN", "spt"))
    assert answer.status == "refused"
    assert "unknown_drum_center" in {issue.code for issue in answer.issues}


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
