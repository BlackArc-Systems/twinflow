"""A vendor swap is stored with the problem and the rush plan it shaped, never made in silence.

`ErpPolicy.vendor_swap = "when_faster"` changes lead times. The stored `problems` and rush
`plans` records list each swap under `vendor_swaps`; a record without a swap has no such key.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _fake_portfolio import FakePortfolioApi, tiny_profile, tiny_shop

from twinflow.application.planning import PlanningService
from twinflow.application.workspace import Workspace
from twinflow.erp.build import RushOrder
from twinflow.erp.schema import ErpSnapshot

CALLER = "arc"


def _with_outside_step(snapshot: ErpSnapshot) -> ErpSnapshot:
    """The tiny shop with a slow outside step, and one faster vendor, ending every route."""
    data = snapshot.model_dump(mode="json", exclude={"digest"})
    outside = {
        "outside": {"vendor_id": "SLOW", "lead_seconds": 7200.0},
        "outside_alternates": [{"vendor_id": "FAST", "lead_seconds": 3600.0}],
        "options": [],
        "op_id": "OUT",
        "sequence": 9_999,
        "batch": None,
        "crew": None,
    }
    data["production_orders"][0]["operations"].append(
        {
            **data["production_orders"][0]["operations"][0],
            **outside,
            "status": "pending",
            "current_machine_id": None,
        }
    )
    for routing in data["routings"]:
        routing["operations"].append({**routing["operations"][0], **outside})
    return ErpSnapshot.model_validate(data)


@pytest.mark.parametrize("rule, swapped", [("never", False), ("when_faster", True)])
def test_stored_problem_and_rush_plan_name_every_vendor_swap(
    tmp_path: Path, rule: str, swapped: bool
) -> None:
    workspace = Workspace(tmp_path)
    service = PlanningService(workspace, portfolio=FakePortfolioApi())
    profile = tiny_profile()
    policy = profile.erp.model_copy(update={"vendor_swap": rule})
    built = service.build_problem(
        _with_outside_step(tiny_shop()), profile.model_copy(update={"erp": policy})
    )
    problem = workspace.repository.get("problems", built.problem_id)
    solved = service.solve_portfolio(built.problem_id, request_key="solve", caller_id=CALLER)
    order = RushOrder.model_validate(
        {"order_id": "RUSH-1", "item_id": "WIDGET", "quantity": 2.0, "due": "2026-10-30T18:00:00Z"}
    )
    rush = service.insert_rush_order(
        solved.plan_ids[0], order, request_key="rush", caller_id=CALLER
    )
    plan = workspace.repository.get("plans", rush.plan_id)
    assert ("vendor_swaps" in problem, "vendor_swaps" in plan) == (swapped, swapped)
    if swapped:
        assert [swap["to_vendor_id"] for swap in problem["vendor_swaps"]] == ["FAST"]
        assert [swap["operation_id"] for swap in plan["vendor_swaps"]] == ["RUSH-1:OUT"]
    workspace.close()
