"""The cause chain of a late order: what each hour of waiting was for, with the record.

`explain_late` already gives sentences, and names a job ahead and a closed machine there. New
here: the chain as data, and material and vendor time told apart from release and queue time.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import Data, daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.explain import explain_late
from twinflow.flow.plan import plan

EDD: dict[str, Any] = {"id": "shop", "version": 1, "solvers": {"daily": ["edd"]}}
TODAY = "2026-10-05"
DAY = 86_400.0


def _explained(shop: ErpSnapshot, number: str = "WO-1") -> Any:
    return explain_late(plan(shop, EDD), number, EDD)


def _chain(shop: ErpSnapshot, number: str = "WO-1") -> list[tuple[str, str | None, str]]:
    return [(link.cause, link.record, link.hours) for link in _explained(shop, number).chain]


def _coating(number: str) -> Data:
    outside = {"vendor_id": "V-1", "lead_seconds": DAY}
    return step(number, 0, options=[], outside=outside)


def _with_steel(*supply: Data, **extra: Any) -> ErpSnapshot:
    need = {
        "item_id": "steel",
        "qty_required": 5.0,
        "qty_issued": 0.0,
        "lineage": {"table": "Material", "key": ["steel"]},
    }
    items = [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]
    return snapshot(
        order("WO-1", TODAY, step("10", 4), materials=[need], **extra),
        items=items,
        purchase_lines=list(supply),
    )


def _purchase(number: str, promised: str, quantity: float) -> Data:
    return {
        "order_type": "PO",
        "order_nbr": number,
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "qty_ordered": quantity,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": promised,
        "receipts": [],
        "lineage": {"table": "Purchase", "key": [number, "1"]},
    }


def test_a_job_ahead_is_named_by_its_order_number() -> None:
    shop = snapshot(order("WO-1", TODAY, step("10", 8)), order("WO-2", TODAY, step("10", 6)))
    assert _chain(shop, "WO-2") == [("job_ahead", "WO-1", "8.000")]


def test_a_closed_machine_is_a_calendar_cause() -> None:
    shop = snapshot(order("WO-1", TODAY, step("10", 2)), calendar=daily_hours(13, 17))
    assert _chain(shop) == [("calendar", "PRESS-1", "1.000")]


def test_material_names_the_purchase_order_that_completes_it() -> None:
    # PO-7 brings 3 of 5 today; PO-8 brings the rest at midnight, 12 h from now
    shop = _with_steel(_purchase("PO-7", TODAY, 3.0), _purchase("PO-8", "2026-10-06", 2.0))
    assert _chain(shop) == [("material", "PO-8", "12.000")]


def test_late_material_is_the_cause_also_when_another_order_had_the_machine() -> None:
    # WO-2 has the press for 6 h; the steel of WO-1 comes 12 h from now
    steel = _with_steel(_purchase("PO-7", "2026-10-06", 5.0))
    other = snapshot(order("WO-2", TODAY, step("10", 6))).production_orders
    shop = steel.model_copy(update={"production_orders": (*steel.production_orders, *other)})
    assert _chain(shop) == [("material", "PO-7", "12.000")]


def test_a_release_date_is_not_called_material() -> None:
    shop = snapshot(order("WO-1", TODAY, step("10", 4), release_date="2026-10-06"))
    assert _chain(shop) == [("release", "WO-1", "12.000")]


@pytest.mark.parametrize(
    ("released", "expected"),
    [
        ("2026-10-06", [("material", "PO-7", "24.000"), ("release", "WO-1", "12.000")]),
        ("2026-10-07", [("release", "WO-1", "36.000")]),
    ],
)
def test_release_and_material_share_one_wait_without_counting_twice(
    released: str, expected: list[tuple[str, str, str]]
) -> None:
    """The release date takes the time up to itself; later material takes only the rest."""
    promised = "2026-10-07" if len(expected) == 2 else "2026-10-06"
    shop = _with_steel(_purchase("PO-7", promised, 5.0), release_date=released)
    assert sorted(_chain(shop)) == expected


def test_vendor_time_between_two_steps_is_told_apart_from_queue_time() -> None:
    # 1 h to move, 24 h at the vendor, 2 h of queue at the packing center
    shop = snapshot(
        order(
            "WO-1",
            TODAY,
            step("10", 2, move_seconds=3600.0),
            _coating("20"),
            step("30", 1, "PACK", queue_seconds=7200.0),
        ),
        machines={"PRESS-1": "PRESS", "PACK-1": "PACK"},
    )
    assert sorted(_chain(shop)) == [("queue", "PACK", "3.000"), ("vendor", "V-1", "24.000")]


@pytest.mark.parametrize("vendor_first", [True, False])
def test_vendor_time_at_either_end_of_the_route_is_named(vendor_first: bool) -> None:
    """The engine takes it off the dates, so today no wait shows it at all."""
    steps = (_coating("5"), step("10", 2)) if vendor_first else (step("10", 2), _coating("20"))
    assert ("vendor", "V-1", "24.000") in _chain(snapshot(order("WO-1", TODAY, *steps)))


def test_the_chain_runs_back_from_the_last_step() -> None:
    shop = snapshot(
        order("WO-1", "2026-10-04", step("10", 8)),
        order("WO-2", TODAY, step("10", 1), step("20", 1, "PACK", queue_seconds=10_800.0)),
        machines={"PRESS-1": "PRESS", "PACK-1": "PACK"},
    )
    assert _chain(shop, "WO-2") == [("queue", "PACK", "3.000"), ("job_ahead", "WO-1", "8.000")]


def test_days_late_and_a_sentence_for_each_link() -> None:
    # WO-2 ends at 14 h, due at 12 h: 2 h / 24 = 0.083 days
    shop = snapshot(order("WO-1", TODAY, step("10", 8)), order("WO-2", TODAY, step("10", 6)))
    late = _explained(shop, "WO-2")
    assert late.days_late == "0.083"
    assert [link.text for link in late.chain] == [
        "Step 10 of WO-2 waited 8.00 hours for PRESS-1, which ran step 10 of WO-1."
    ]


def test_an_order_on_time_is_zero_days_late() -> None:
    shop = snapshot(order("WO-1", TODAY, step("10", 1)))
    answer = _explained(shop)
    assert (answer.status, answer.days_late, answer.chain) == ("explained", "0.000", ())
