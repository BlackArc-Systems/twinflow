"""Which item a blocked order names when several are missing.

An item that no supply covers comes first, else the item that arrives last. On a tie it is the
lowest item id. The order has 10 h of work and is due in 60 h, so ratio 1 releases it at 40 h,
2026-10-07 at 04:00.
"""

from __future__ import annotations

from importlib import import_module

import pytest
from _flow_shop import Data, order, snapshot, step

POLICY = {
    "id": "shop",
    "version": 1,
    "flow_control": {"release_rule": "buffer_gate", "buffer_ratio": 1.0},
}
SHORT, LATE = "material_short", "material_late"


def _need(item: str, op_id: str | None) -> Data:
    return {
        "item_id": item,
        "op_id": op_id,
        "qty_required": 5.0,
        "qty_issued": 0.0,
        "lineage": {"table": "Material", "key": [item]},
    }


def _purchase(item: str, promised: str) -> Data:
    return {
        "order_type": "PO",
        "order_nbr": f"PO-{item}",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": item,
        "qty_ordered": 5.0,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": promised,
        "receipts": [],
        "lineage": {"table": "Purchase", "key": [item, "1"]},
    }


def _stock(item: str, quantity: float) -> Data:
    lineage = {"table": "Stock", "key": [item]}
    return {"item_id": item, "qty_available": quantity, "lineage": lineage}


@pytest.mark.parametrize("ops", [(None, None), ("10", "10"), ("10", "20"), ("20", "10")])
@pytest.mark.parametrize("listed", [("paint", "steel"), ("steel", "paint")])
@pytest.mark.parametrize(
    ("paint", "steel", "item", "reason"),
    [
        # Each item: its promised date, or the pieces in stock of the 5 it takes
        (0, "2026-10-10", "paint", SHORT),
        ("2026-10-10", 0, "steel", SHORT),
        ("2026-10-10", 4, "steel", SHORT),
        (0, 0, "paint", SHORT),
        ("2026-10-10", "2026-10-08", "paint", LATE),
        ("2026-10-08", "2026-10-10", "steel", LATE),
        ("2026-10-08", "2026-10-08", "paint", LATE),
        ("2026-10-06", "2026-10-08", "steel", LATE),  # the paint is in time
    ],
)
def test_the_item_that_holds_the_order_longest_is_named(
    paint: str | int,
    steel: str | int,
    item: str,
    reason: str,
    listed: tuple[str, str],
    ops: tuple[str | None, str | None],
) -> None:
    supply = {"paint": paint, "steel": steel}
    materials = [_need(name, op_id) for name, op_id in zip(listed, ops, strict=True)]
    waiting = order(
        "WO-1", "2026-10-07", step("10", 5), step("20", 5), status="planned", materials=materials
    )
    shop = snapshot(
        waiting,
        items=[
            {"id": n, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [n]}}
            for n in ("bracket", "paint", "steel")
        ],
        inventory=[_stock(n, given) for n, given in supply.items() if isinstance(given, int)],
        purchase_lines=[_purchase(n, day) for n, day in supply.items() if isinstance(day, str)],
    )
    (row,) = import_module("twinflow.flow.release").release(shop, POLICY).blocked
    ready_on = None if reason == SHORT else f"{supply[item]}T00:00:00+00:00"
    assert (row.item, row.reason, row.ready_on) == (item, reason, ready_on)
