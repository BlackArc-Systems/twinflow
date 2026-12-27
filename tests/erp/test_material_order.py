"""`ErpPolicy.material_order`: who gets scarce material first.

"due" (the default) serves the earliest due date first, then the higher weight class.
"class" serves the higher weight class first, then the earliest due date. The order id is
the last tie-break in both.
"""

from __future__ import annotations

from typing import Any

import pytest
from _factories import lineage
from fixtures.generate import small_shop
from pydantic import ValidationError

from twinflow.erp._jobs import job_heads, jobs_order
from twinflow.erp.build import build_problem_from_erp
from twinflow.erp.profile import ErpPolicy, PlanningProfile, load_planning_profile
from twinflow.erp.schema import ErpSnapshot

DUE_FIRST = load_planning_profile("")
CLASS_FIRST = load_planning_profile('[erp]\nmaterial_order = "class"\n')


WIRE = "WIRE-SS-1.6"


def _order(base: dict[str, Any], order_id: str, due: str, *, rush: bool) -> dict[str, Any]:
    need = {"item_id": WIRE, "op_id": None, "qty_required": 10.0, "qty_issued": 0.0}
    steps = [
        {**op, "lineage": lineage("OrderOp", order_id, op["op_id"])} for op in base["operations"]
    ]
    return {
        **base,
        "id": order_id,
        "due_date": due,
        "rush": rush,
        "release_date": None,
        "operations": steps,
        "materials": [{**need, "lineage": lineage("Material", order_id)}],
        "lineage": lineage("ProdOrder", order_id),
    }


@pytest.fixture
def shop() -> ErpSnapshot:
    """Ten kilograms of wire on the shelf, a hundred on a purchase order; each order needs
    ten. The rush order is due last, and the two plain orders share a due date."""
    data = small_shop().model_dump(mode="json")
    data.pop("digest")
    base = next(o for o in data["production_orders"] if o["id"] == "MO-0003")
    bought = {**data["purchase_lines"][0], "item_id": WIRE, "promised_date": "2026-10-20"}
    shelf = {**data["inventory"][0], "item_id": WIRE, "qty_available": 10.0}
    data.update(
        production_orders=[
            _order(base, "B", "2026-10-26", rush=False),
            _order(base, "A", "2026-10-26", rush=False),
            _order(base, "R", "2026-10-30", rush=True),
        ],
        purchase_lines=[{**bought, "qty_ordered": 100.0}],
        inventory=[shelf],
    )
    return ErpSnapshot.model_validate(data)


def _order_ids(shop: ErpSnapshot, policy: ErpPolicy) -> list[str]:
    return jobs_order(job_heads(shop, policy), policy)


def _waits(shop: ErpSnapshot, profile: PlanningProfile) -> set[str]:
    """The orders whose material comes from the purchase order, not from the shelf."""
    result = build_problem_from_erp(shop, profile)
    assert result.request is not None, result.issues
    return {job.id for job in result.request.problem.jobs if job.release > 0}


def test_the_order_of_the_walk_follows_the_setting(shop: ErpSnapshot) -> None:
    assert _order_ids(shop, DUE_FIRST.erp) == ["A", "B", "R"]
    assert _order_ids(shop, CLASS_FIRST.erp) == ["R", "A", "B"]


def test_the_setting_decides_who_gets_the_stock_on_the_shelf(shop: ErpSnapshot) -> None:
    assert _waits(shop, DUE_FIRST) == {"B", "R"}
    assert _waits(shop, CLASS_FIRST) == {"A", "B"}


def test_another_word_is_refused() -> None:
    with pytest.raises(ValidationError, match="material_order"):
        ErpPolicy.model_validate({"material_order": "luck"})
