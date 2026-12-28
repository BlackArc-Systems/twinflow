"""The release list and orders with the `rush` flag: released now, unless something stops them.

`AS_OF` is Monday 2026-10-05 at noon. The order has 10 h of work. Due on 2026-10-07 (60 h) with
ratio 1, it would be held until 40 h without the flag. The calendars end after 4 x 1 day.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest
from _flow_shop import AS_OF, Data, order, snapshot, step

DUE = "2026-10-07"
# In time, without a date, and after the calendars end
DUES = (DUE, None, "2026-10-12")


def _release(
    *orders: Data, rule: str = "buffer_gate", ratio: float | None = 1.0, **supply: Any
) -> Any:
    items = [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]
    policy = {
        "id": "shop",
        "version": 1,
        "horizon": {"days": 1},
        "flow_control": {"release_rule": rule, "buffer_ratio": ratio},
    }
    shop = snapshot(*orders, items=items, **supply)
    return import_module("twinflow.flow.release").release(shop, policy)


def _rush(due: str | None = DUE, **extra: Any) -> Data:
    return order("WO-9", due, step("10", 10), **{"status": "planned", "rush": True, **extra})


def _rows(answer: Any) -> list[tuple[str, str, str | None, str]]:
    """Every row with its list."""
    assert answer.status == "answered", answer.issues
    return [
        (name, row.order, row.release_by, row.reason)
        for name in ("release", "hold", "blocked")
        for row in getattr(answer, name)
    ]


def _needs_steel() -> list[Data]:
    lineage = {"table": "Material", "key": ["steel"]}
    return [{"item_id": "steel", "qty_required": 5.0, "qty_issued": 0.0, "lineage": lineage}]


def _purchase(promised: str) -> Data:
    return {
        "order_type": "PO",
        "order_nbr": "PO-7",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "qty_ordered": 5.0,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": promised,
        "receipts": [],
        "lineage": {"table": "Purchase", "key": ["PO-7", "1"]},
    }


@pytest.mark.parametrize("due", DUES)
def test_a_rush_order_is_released_now(due: str | None) -> None:
    assert _rows(_release(_rush(due))) == [("release", "WO-9", AS_OF, "rush")]


def test_at_order_keeps_its_own_reason() -> None:
    assert _rows(_release(_rush(), rule="at_order")) == [("release", "WO-9", None, "at_order")]


@pytest.mark.parametrize("stopped", [{"hold": True}, {"status": "on_hold"}])
def test_on_hold_wins_over_rush_and_missing_material(stopped: Data) -> None:
    (row,) = _release(_rush(materials=_needs_steel(), **stopped)).hold
    assert (row.order, row.reason) == ("WO-9", "on_hold")


@pytest.mark.parametrize("due", DUES)
@pytest.mark.parametrize(
    ("promised", "listed", "reason", "ready_on"),
    [
        (None, "blocked", "material_short", None),
        # Before the release date of 40 h, but after now
        ("2026-10-06", "blocked", "material_late", "2026-10-06T00:00:00+00:00"),
        ("2026-10-05", "release", "rush", None),
    ],
)
def test_material_that_is_not_there_now_blocks_a_rush_order(
    due: str | None, promised: str | None, listed: str, reason: str, ready_on: str | None
) -> None:
    bought = [_purchase(promised)] if promised else []
    answer = _release(_rush(due, materials=_needs_steel()), purchase_lines=bought)
    assert [(name, why) for name, _, _, why in _rows(answer)] == [(listed, reason)]
    (row,) = getattr(answer, listed)
    assert row.ready_on == ready_on


def test_a_rush_order_needs_no_ratio() -> None:
    assert _rows(_release(_rush(), ratio=None)) == [("release", "WO-9", AS_OF, "rush")]


def test_another_order_without_a_ratio_still_refuses_the_list() -> None:
    other = order("WO-1", DUE, step("10", 10), status="planned")
    answer = _release(_rush(), other, ratio=None)
    assert answer.status == "refused"
    named = [issue.record for issue in answer.issues if issue.code == "buffer_ratio_missing"]
    assert named == ["WO-1"]
