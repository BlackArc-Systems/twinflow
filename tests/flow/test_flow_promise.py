"""`promise()` on a snapshot, worked by hand. The shop is always open.

A bracket takes CUT 2 h, MILL 3 h and PACK 1 h a piece. The drum is MILL, and WO-1 has it from 0
to 20 h. So one bracket is at the drum from 20 to 23 h and done at 24 h. Half of the 4 h buffer
gives 26 h.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import Data, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow import BusyCenter, PromiseAnswer, promise

MACHINES = {"CUT-1": "CUT", "MILL-1": "MILL", "PACK-1": "PACK"}
PROGRESS = ("status", "qty_to_produce", "qty_complete", "qty_scrapped", "qty_remaining")
LINEAGE = {"table": "Part", "key": ["bracket"]}
ROUTE = (("10", 2.0, "CUT"), ("20", 3.0, "MILL"), ("30", 1.0, "PACK"))


def _policy(**sections: Any) -> Data:
    return {
        "id": "shop",
        "version": 1,
        "solvers": {"daily": ["edd"], "drum": ["edd"]},
        "constraints": {"drum_center": "MILL"},
        "flow_control": {"shipping_buffer_hours": 4},
        **sections,
    }


def _routing(number: str, *steps: tuple[str, float, str], item: str = "bracket") -> Data:
    operations = []
    for op_id, hours, center in steps:
        whole = step(op_id, hours, center)
        operations.append({name: whole[name] for name in whole if name not in PROGRESS})
    return {"id": number, "item_id": item, "operations": operations, "lineage": LINEAGE}


def _shop(*more: Data, **extra: Any) -> ErpSnapshot:
    given = {"machines": MACHINES, "routings": [_routing("R-1", *ROUTE)], **extra}
    return snapshot(order("WO-1", "2026-10-06", step("20", 20, "MILL")), *more, **given)


def _answered(shop: ErpSnapshot, quantity: float = 1, **options: Any) -> PromiseAnswer:
    options = {"policy": _policy(), "item": "bracket", **options}
    answer = promise(shop, quantity, **options)
    assert answer.status == "answered", answer.issues
    return answer


def _refusal(shop: ErpSnapshot, quantity: float = 1, **options: Any) -> tuple[str, str | None]:
    options = {"policy": _policy(), "item": "bracket", **options}
    answer = promise(shop, quantity, **options)
    assert (answer.status, answer.date) == ("refused", None)
    (issue,) = answer.issues
    assert issue.severity == "hard"
    return issue.code, issue.record


# --- the date ------------------------------------------------------------------------------------


def test_the_first_gap_at_the_drum_gives_the_date() -> None:
    answer = _answered(_shop())
    assert answer.earliest == "2026-10-06T12:00:00+00:00"
    assert answer.date == "2026-10-06T14:00:00+00:00"
    assert (answer.limiting_center, answer.drum_start) == ("MILL", "2026-10-06T08:00:00+00:00")
    assert (answer.drum_hours, answer.buffer_hours) == ("3.000", "2.000")
    assert (answer.item, answer.routing) == ("bracket", "R-1")
    assert answer.busy_centers == ()
    assert answer.source.method == "promise"


def test_the_quantity_counts() -> None:
    # MILL 20 to 26, PACK 2 h, buffer 2 h
    assert _answered(_shop(), 2).date == "2026-10-06T18:00:00+00:00"


def test_the_ratio_of_the_part_wins() -> None:
    # 6 h of work at ratio 1, half of it: 24 + 3
    assert _answered(_shop(), buffer_ratio=1.0).date == "2026-10-06T15:00:00+00:00"


def test_a_slower_free_drum_machine_takes_its_own_time() -> None:
    shop = _shop(machines={**MACHINES, "MILL-2": "MILL"})
    slow = tuple(
        machine.model_copy(update={"efficiency": 0.5}) if machine.id == "MILL-2" else machine
        for machine in shop.machines
    )
    answer = _answered(shop.model_copy(update={"machines": slow}))
    # CUT to 2 h, MILL-2 takes 6 h, PACK to 9 h, buffer 2 h
    assert (answer.drum_start, answer.drum_hours) == ("2026-10-05T14:00:00+00:00", "6.000")
    assert answer.date == "2026-10-05T23:00:00+00:00"


def test_a_part_beside_the_drum_has_no_limiting_center() -> None:
    shop = _shop(routings=[_routing("R-1", ("10", 2.0, "CUT"))])
    answer = _answered(shop)
    assert (answer.limiting_center, answer.drum_start, answer.drum_hours) == (None, None, None)
    assert answer.date == "2026-10-05T16:00:00+00:00"


def test_a_routing_can_be_named_and_an_item_takes_its_lowest_one() -> None:
    routings = [_routing("R-2", ("10", 2.0, "CUT")), _routing("R-1", *ROUTE)]
    shop = _shop(routings=routings)
    assert _answered(shop).routing == "R-1"
    named = _answered(shop, item=None, routing="R-2")
    assert (named.item, named.routing) == ("bracket", "R-2")


def test_the_same_question_has_the_same_run_id() -> None:
    ids = [_answered(_shop(), quantity).source.run_id for quantity in (1, 1, 2)]
    assert ids[0] == ids[1] != ids[2]


# --- warnings ------------------------------------------------------------------------------------


def test_a_center_over_85_percent_is_named() -> None:
    # PACK has 24 h of work due before the promised date, in 26 open hours
    packing = order("WO-2", "2026-10-05", step("30", 24, "PACK"))
    answer = _answered(_shop(packing))
    assert answer.date == "2026-10-06T14:00:00+00:00"
    assert answer.busy_centers == (BusyCenter(center="PACK", load="0.923"),)


def _steel(**extra: Any) -> ErpSnapshot:
    item = {"uom": "piece", "attributes": {}, "lineage": LINEAGE}
    line = {"item_id": "steel", "qty_per": 2.0, "uom": "piece"}
    bom = {"id": "B-1", "item_id": "bracket", "revision": "A", "lines": [line], "lineage": LINEAGE}
    items = [{"id": "bracket", **item}, {"id": "steel", **item}]
    return _shop(items=items, boms=[bom], **extra)


def _stock(quantity: float) -> list[Data]:
    return [{"item_id": "steel", "qty_available": quantity, "lineage": LINEAGE}]


def test_material_in_stock_is_not_named() -> None:
    assert _answered(_steel(inventory=_stock(2))).issues == ()


def test_a_part_without_a_bill_of_material_is_named_as_not_checked() -> None:
    answer = _answered(_shop())
    (issue,) = answer.issues
    assert (issue.code, issue.severity, issue.record) == ("material_not_checked", "soft", "bracket")
    assert answer.date == "2026-10-06T14:00:00+00:00"


def test_short_material_is_named_and_does_not_move_the_date() -> None:
    answer = _answered(_steel(inventory=_stock(1)))
    (issue,) = answer.issues
    assert (issue.code, issue.severity, issue.record) == ("material_short", "soft", "steel")
    assert answer.date == "2026-10-06T14:00:00+00:00"


def test_late_material_is_named_with_its_date() -> None:
    bought = {
        "order_type": "PO",
        "order_nbr": "PO-7",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "status": "open",
        "qty_ordered": 10.0,
        "qty_received": 0.0,
        "promised_date": "2026-10-08",
        "receipts": [],
        "lineage": LINEAGE,
    }
    vendors = [{"id": "V-1", "lineage": LINEAGE}]
    answer = _answered(_steel(purchase_lines=[bought], vendors=vendors))
    (issue,) = answer.issues
    assert (issue.code, issue.severity, issue.record) == ("material_late", "soft", "steel")
    assert "2026-10-08T00:00:00+00:00" in issue.message
    assert answer.date == "2026-10-06T14:00:00+00:00"


def test_steps_that_may_not_pause_make_the_date_uncertain() -> None:
    answer = _answered(_shop(), policy=_policy(horizon={"shift_crossing": "forbid"}))
    assert ("promise_can_be_early", "soft") in {(i.code, i.severity) for i in answer.issues}


# --- refusals ------------------------------------------------------------------------------------


def test_a_promise_needs_a_drum_and_a_buffer() -> None:
    assert _refusal(_shop(), policy=_policy(constraints={}))[0] == "drum_center_missing"
    bare = _refusal(_shop(), policy=_policy(flow_control={}))
    assert bare == ("buffer_ratio_missing", "bracket")


@pytest.mark.parametrize("quantity", [0, -1, float("nan"), float("inf")])
def test_a_quantity_that_is_not_above_zero_is_refused(quantity: float) -> None:
    assert _refusal(_shop(), quantity)[0] == "quantity_invalid"


def test_an_unknown_part_is_refused_by_name() -> None:
    assert _refusal(_shop(), item="gear") == ("no_routing", "gear")
    assert _refusal(_shop(), item=None, routing="R-9") == ("no_routing", "R-9")
    assert _refusal(_shop(), item=None)[0] == "part_missing"


def test_a_ratio_outside_its_limits_is_refused() -> None:
    assert _refusal(_shop(), buffer_ratio=0.0) == ("buffer_ratio_invalid", "bracket")
