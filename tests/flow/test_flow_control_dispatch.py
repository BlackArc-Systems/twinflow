"""Buffer status of the open orders, and the ranked list of one center.

`AS_OF` is noon; a due date ends at midnight, so an order due today has 12 h left.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest
from _flow_shop import AS_OF, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot

TODAY, TOMORROW = "2026-10-05", "2026-10-06"
MACHINES = {"PRESS-1": "PRESS", "PACK-1": "PACK"}


def _policy(ratio: float | None = 1.0) -> dict[str, Any]:
    return {"id": "shop", "version": 1, "flow_control": {"buffer_ratio": ratio}}


def _status(shop: ErpSnapshot, policy: Any, **options: Any) -> Any:
    return import_module("twinflow.flow.release").buffer_status(shop, policy, **options)


def _dispatch(shop: ErpSnapshot, center: str, policy: Any, **options: Any) -> Any:
    return import_module("twinflow.flow.release").dispatch_list(shop, center, policy, **options)


def _ranked(answer: Any) -> list[str]:
    assert answer.status == "answered"
    assert [row.rank for row in answer.rows] == list(range(1, len(answer.rows) + 1))
    return [row.order for row in answer.rows]


def _press_queue() -> ErpSnapshot:
    """Buffer = work (ratio 1); one step each, so all of the work is left.

    WO-1: 12 - 8 = 4 h to spare of 8 h, used 0.5, threat 1 / 0.5 = 2
    WO-2: 36 - 20 = 16 h to spare of 20 h, used 0.2, threat 1 / 0.8 = 1.25
    WO-3: 12 - 12 = 0 h to spare, used 1, no buffer left
    WO-4: due yesterday, black
    """
    return snapshot(
        order("WO-1", TODAY, step("10", 8)),
        order("WO-2", TOMORROW, step("10", 20)),
        order("WO-3", TODAY, step("10", 12)),
        order("WO-4", "2026-10-04", step("10", 1)),
    )


# --- buffer status -------------------------------------------------------------------------------


def test_buffer_status_by_hand_worst_first() -> None:
    answer = _status(_press_queue(), _policy())
    rows = [(r.order, r.zone, r.buffer_used, r.buffer_hours, r.hours_to_due) for r in answer.rows]
    assert rows == [
        # past due: no time left, 1 h of work: 1 + 1/1 = 2
        ("WO-4", "black", "2.000", "1.000", "0.000"),
        ("WO-3", "red", "1.000", "12.000", "12.000"),
        ("WO-1", "yellow", "0.500", "8.000", "12.000"),
        ("WO-2", "green", "0.200", "20.000", "36.000"),
    ]
    assert {row.buffer for row in answer.rows} == {"shipping"}


def test_buffer_status_is_about_released_orders() -> None:
    shop = snapshot(
        order("WO-1", TODAY, step("10", 8)),
        order("WO-2", TODAY, step("10", 8), status="planned"),
        order("WO-3", TODAY, step("10", 8), status="in_process"),
        order("WO-4", TODAY, step("10", 8), status="complete"),
    )
    assert [row.order for row in _status(shop, _policy()).rows] == ["WO-1", "WO-3"]


def test_buffer_status_of_named_orders_only() -> None:
    answer = _status(_press_queue(), _policy(), orders=("WO-1", "WO-4"))
    assert [row.order for row in answer.rows] == ["WO-4", "WO-1"]
    unknown = _status(_press_queue(), _policy(), orders=("WO-77",))
    assert (unknown.status, unknown.rows) == ("refused", ())
    assert [(i.code, i.record) for i in unknown.issues] == [("order_not_found", "WO-77")]


def test_an_order_without_a_due_date_is_named_and_has_no_zone() -> None:
    shop = snapshot(order("WO-1", None, step("10", 8)), order("WO-2", TODAY, step("10", 8)))
    answer = _status(shop, _policy())
    assert [row.order for row in answer.rows] == ["WO-2"]
    assert ("no_due_date", "WO-1") in [(issue.code, issue.record) for issue in answer.issues]


def test_finished_pieces_shrink_the_work_left_and_not_the_buffer() -> None:
    # Half of the 8 h is done: 4 h left, 12 - 4 = 8 h to spare of an 8 h buffer: 1 - 8/8 = 0
    half = step("10", 8, qty_complete=0.5, qty_remaining=0.5)
    (row,) = _status(snapshot(order("WO-1", TODAY, half)), _policy()).rows
    assert (row.buffer_hours, row.buffer_used, row.zone) == ("8.000", "0.000", "green")


@pytest.mark.parametrize("ask", ["status", "dispatch"])
def test_without_a_ratio_the_answer_is_a_named_error(ask: str) -> None:
    shop, policy = _press_queue(), _policy(None)
    answer = _status(shop, policy) if ask == "status" else _dispatch(shop, "PRESS", policy)
    assert (answer.status, answer.rows) == ("refused", ())
    assert {issue.code for issue in answer.issues} == {"buffer_ratio_missing"}


def test_the_source_names_the_question_and_the_policy() -> None:
    answer = _status(_press_queue(), _policy())
    assert (answer.source.method, answer.source.as_of) == ("buffer_status", AS_OF)
    assert answer.source.policy.id == "shop"
    assert _dispatch(_press_queue(), "PRESS", _policy()).source.method == "dispatch_list"


# --- dispatch list -------------------------------------------------------------------------------


def test_no_buffer_left_ranks_first_then_the_threat_level() -> None:
    answer = _dispatch(_press_queue(), "PRESS", _policy())
    assert _ranked(answer) == ["WO-4", "WO-3", "WO-1", "WO-2"]
    assert [row.threat_level for row in answer.rows] == [None, None, "2.000", "1.250"]


def test_no_buffer_left_beats_any_threat_level() -> None:
    """WO-2 has 1 of 100 h of work left and no buffer; WO-1 has all of its work left.

    WO-1: 12 - 11.5 = 0.5 h of 11.5 h left, threat 23. WO-2: 12 h of vendor and work left.
    """
    done = step("10", 99, status="complete", qty_complete=1.0, qty_remaining=0.0)
    outside = {"vendor_id": "V-1", "lead_seconds": 11 * 3600.0}
    coating = step("30", 0, options=[], outside=outside)
    shop = snapshot(
        order("WO-1", TODAY, step("10", 11.5)),
        order("WO-2", TODAY, done, step("20", 1), coating),
    )
    assert _ranked(_dispatch(shop, "PRESS", _policy())) == ["WO-2", "WO-1"]


def _part_done() -> ErpSnapshot:
    """Both have 8 h left and 12 - 8 = 4 h to spare. WO-1 did 24 h before."""
    done = step("10", 24, status="complete", qty_complete=1.0, qty_remaining=0.0)
    return snapshot(order("WO-1", TODAY, done, step("20", 8)), order("WO-2", TODAY, step("10", 8)))


def test_with_a_ratio_the_same_time_and_work_left_give_the_same_threat() -> None:
    """The finished work is in both shares, so it cancels out.

    WO-1: 8/32 of the work, 4/32 of the buffer: 2. WO-2: 8/8 and 4/8: 2.
    """
    answer = _dispatch(_part_done(), "PRESS", _policy())
    assert [(row.order, row.threat_level, row.buffer_used) for row in answer.rows] == [
        ("WO-1", "2.000", "0.875"),
        ("WO-2", "2.000", "0.500"),
    ]


def test_with_fixed_hours_finished_work_lowers_the_rank() -> None:
    # Both have 4 of 8 h of buffer left. WO-1: 8/32 / 0.5 = 0.5. WO-2: 1 / 0.5 = 2
    policy = {"id": "shop", "version": 1, "flow_control": {"shipping_buffer_hours": 8}}
    answer = _dispatch(_part_done(), "PRESS", policy)
    assert [(row.order, row.threat_level) for row in answer.rows] == [
        ("WO-2", "2.000"),
        ("WO-1", "0.500"),
    ]


def test_only_the_next_step_of_an_order_waits_at_a_center() -> None:
    shop = snapshot(
        order("WO-1", TODAY, step("10", 1), step("20", 2, "PACK")),
        order("WO-2", TODAY, step("10", 1, "PACK")),
        machines=MACHINES,
    )
    (press,) = _dispatch(shop, "PRESS", _policy()).rows
    assert (press.order, press.step, press.next_center) == ("WO-1", "10", "PACK")
    (pack,) = _dispatch(shop, "PACK", _policy()).rows
    assert (pack.order, pack.step, pack.next_center) == ("WO-2", "10", None)


def test_an_order_that_is_not_released_or_on_hold_is_not_on_the_list() -> None:
    shop = snapshot(
        order("WO-1", TODAY, step("10", 1), status="planned"),
        order("WO-2", TODAY, step("10", 1), hold=True),
        order("WO-3", TODAY, step("10", 1)),
    )
    assert _ranked(_dispatch(shop, "PRESS", _policy())) == ["WO-3"]


def test_the_running_step_keeps_the_first_place() -> None:
    running = step("10", 1, status="in_process", current_machine_id="PRESS-1")
    shop = snapshot(
        order("WO-1", "2026-10-09", running, status="in_process"),
        order("WO-2", "2026-10-04", step("10", 1)),
    )
    answer = _dispatch(shop, "PRESS", _policy())
    assert _ranked(answer) == ["WO-1", "WO-2"]
    assert [row.pinned for row in answer.rows] == [True, False]


def test_an_order_without_a_due_date_comes_last() -> None:
    shop = snapshot(order("WO-1", None, step("10", 1)), order("WO-2", "2026-11-30", step("10", 1)))
    answer = _dispatch(shop, "PRESS", _policy())
    assert _ranked(answer) == ["WO-2", "WO-1"]
    last = answer.rows[-1]
    assert (last.zone, last.buffer_used, last.threat_level) == (None, None, None)


def test_equal_orders_go_by_their_number_as_a_number() -> None:
    shop = snapshot(*(order(f"WO-{n}", TODAY, step("10", 1)) for n in (10, 9, 100)))
    assert _ranked(_dispatch(shop, "PRESS", _policy())) == ["WO-9", "WO-10", "WO-100"]


def test_top_n_keeps_the_most_urgent() -> None:
    assert _ranked(_dispatch(_press_queue(), "PRESS", _policy(), top_n=2)) == ["WO-4", "WO-3"]


def _steel(op_id: str | None) -> dict[str, Any]:
    lineage = {"table": "Material", "key": ["steel"]}
    return {
        "item_id": "steel",
        "op_id": op_id,
        "qty_required": 5.0,
        "qty_issued": 0.0,
        "lineage": lineage,
    }


def _waiting_for_steel(op_id: str | None, promised: str | None, stock: float = 0.0) -> ErpSnapshot:
    """WO-1 is the most urgent and needs steel; WO-2 needs none."""
    bought = {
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
    items = [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]
    held = {
        "item_id": "steel",
        "qty_available": stock,
        "lineage": {"table": "Stock", "key": ["steel"]},
    }
    return snapshot(
        order("WO-1", TODAY, step("10", 11), step("20", 1), materials=[_steel(op_id)]),
        order("WO-2", TOMORROW, step("10", 1)),
        items=items,
        purchase_lines=[bought] if promised else [],
        inventory=[held],
    )


@pytest.mark.parametrize(
    ("op_id", "promised", "stock", "material", "ready_on"),
    [
        (None, "2026-10-07", 0.0, "material_late", "2026-10-07T00:00:00+00:00"),
        ("10", "2026-10-07", 0.0, "material_late", "2026-10-07T00:00:00+00:00"),
        ("10", None, 0.0, "material_short", None),
        ("10", None, 5.0, None, None),
        ("20", "2026-10-07", 0.0, None, None),  # the listed step does not need it
    ],
)
def test_missing_material_is_marked_and_keeps_the_rank(
    op_id: str | None,
    promised: str | None,
    stock: float,
    material: str | None,
    ready_on: str | None,
) -> None:
    answer = _dispatch(_waiting_for_steel(op_id, promised, stock), "PRESS", _policy())
    assert _ranked(answer) == ["WO-1", "WO-2"]
    marks = [(row.material, row.ready_on) for row in answer.rows]
    assert marks == [(material, ready_on), (None, None)]


def test_an_unknown_center_is_refused_and_an_idle_one_is_empty() -> None:
    shop = snapshot(order("WO-1", TODAY, step("10", 1)), machines=MACHINES)
    assert _ranked(_dispatch(shop, "PACK", _policy())) == []
    refused = _dispatch(shop, "GONE", _policy())
    assert refused.status == "refused"
    assert [(i.code, i.record) for i in refused.issues] == [("center_not_found", "GONE")]
