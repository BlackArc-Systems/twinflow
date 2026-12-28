"""A rush order on a routing that names one step twice is refused, never planned short."""

from __future__ import annotations

from _factories import routing, snapshot

from twinflow.erp.build import RushOrder, build_rush_job
from twinflow.erp.profile import load_planning_profile
from twinflow.erp.schema import ErpSnapshot


def test_a_routing_with_one_op_id_twice_is_refused_with_its_key() -> None:
    template = routing()
    first = template["operations"][0]
    template["operations"] = [first, {**first, "sequence": first["sequence"] + 10}]
    shop = ErpSnapshot.model_validate({**snapshot(), "routings": [template]})
    rush = RushOrder.model_validate(
        {
            "order_id": "po1",
            "item_id": template["item_id"],
            "quantity": 1,
            "due": "2026-10-20T00:00:00Z",
        }
    )
    refused = build_rush_job(shop, load_planning_profile(""), rush)
    assert isinstance(refused, tuple)
    (found,) = refused
    assert (found.code, found.severity) == ("duplicate_key", "hard")
    assert found.lineage is not None
    assert found.lineage.model_dump(mode="json") == template["lineage"]
