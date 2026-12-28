"""The release list: release, hold and blocked rows, one reason each.

`AS_OF` is Monday 2026-10-05 at noon. A due date ends at midnight, so an order due on
2026-10-07 has 60 h left. The shop is always open unless a test gives a calendar.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

import pytest
from _flow_shop import AS_OF, Data, daily_hours, order, snapshot, step

from twinflow.flow.policy import policy_ref, resolve

NOW = AS_OF


def _policy(rule: str = "buffer_gate", **settings: Any) -> dict[str, Any]:
    return {"id": "shop", "version": 1, "flow_control": {"release_rule": rule, **settings}}


def _release(shop: Any, policy: Any, **options: Any) -> Any:
    return import_module("twinflow.flow.release").release(shop, policy, **options)


def _planned(number: str, due: str | None, *steps: Data, **extra: Any) -> Data:
    return order(number, due, *steps, **{"status": "planned", **extra})


def _numbers(rows: Any) -> list[str]:
    return [row.order for row in rows]


def _lists(answer: Any) -> dict[str, list[str]]:
    assert answer.status == "answered"
    return {name: _numbers(getattr(answer, name)) for name in ("release", "hold", "blocked")}


def _needs_steel(quantity: float = 5.0, op_id: str | None = None) -> list[Data]:
    lineage = {"table": "Material", "key": ["steel"]}
    return [
        {
            "item_id": "steel",
            "op_id": op_id,
            "qty_required": quantity,
            "qty_issued": 0.0,
            "lineage": lineage,
        }
    ]


def _items() -> list[Data]:
    return [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]


def _purchase(promised: str | None, quantity: float = 5.0) -> Data:
    return {
        "order_type": "PO",
        "order_nbr": "PO-7",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "qty_ordered": quantity,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": promised,
        "receipts": [],
        "lineage": {"table": "Purchase", "key": ["PO-7", "1"]},
    }


def _stock(quantity: float) -> Data:
    lineage = {"table": "Stock", "key": ["steel"]}
    return {"item_id": "steel", "qty_available": quantity, "lineage": lineage}


# --- the date ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ratio", "listed", "release_by", "reason"),
    [
        # 60 h left, 10 h of work. 60 - 10 x (1 + ratio) hours from now:
        (1.0, "hold", "2026-10-07T04:00:00+00:00", "before_release_date"),  # 40 h
        (4.0, "hold", "2026-10-05T22:00:00+00:00", "before_release_date"),  # 10 h
        (4.99, "hold", "2026-10-05T12:06:00+00:00", "before_release_date"),  # 6 min
        (5.0, "release", NOW, "release_date_reached"),  # 0 h
        (6.0, "release", NOW, "release_date_passed"),  # 10 h ago, so now
    ],
)
def test_the_gate_opens_at_due_less_work_and_buffer(
    ratio: float, listed: str, release_by: str, reason: str
) -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    answer = _release(shop, _policy(buffer_ratio=ratio))
    assert _lists(answer)[listed] == ["WO-1"]
    (row,) = getattr(answer, listed)
    assert (row.release_by, row.reason) == (release_by, reason)


def test_the_release_date_counts_open_hours_only() -> None:
    # Open 08-16. Due at the end of Wednesday. 4 h of work and 4 h of buffer fill Wednesday
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 4)), calendar=daily_hours(8, 16))
    (row,) = _release(shop, _policy(buffer_ratio=1.0)).hold
    assert row.release_by == "2026-10-07T08:00:00+00:00"


def test_a_slow_machine_makes_the_work_longer() -> None:
    # 10 h of standard work at 50% is 20 h. 60 - 20 x 2 = 20 h from now
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    slow = tuple(m.model_copy(update={"efficiency": 0.5}) for m in shop.machines)
    (row,) = _release(shop.model_copy(update={"machines": slow}), _policy(buffer_ratio=1.0)).hold
    assert row.release_by == "2026-10-06T08:00:00+00:00"


def test_queue_time_does_not_move_the_release_date() -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10, queue_seconds=36_000.0)))
    (row,) = _release(shop, _policy(buffer_ratio=1.0)).hold
    assert row.release_by == "2026-10-07T04:00:00+00:00"


def test_vendor_time_moves_the_release_date_but_adds_no_buffer() -> None:
    # 60 - 24 at the vendor - 10 x 2 = 16 h from now
    outside = {"vendor_id": "V-1", "lead_seconds": 86_400.0}
    coating = step("20", 0, options=[], outside=outside)
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10), coating))
    (row,) = _release(shop, _policy(buffer_ratio=1.0)).hold
    assert row.release_by == "2026-10-06T04:00:00+00:00"


def test_a_fixed_buffer_sets_the_date_without_a_ratio() -> None:
    # 60 - 10 - 20 = 30 h from now
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    (row,) = _release(shop, _policy(shipping_buffer_hours=20)).hold
    assert row.release_by == "2026-10-06T18:00:00+00:00"


def test_an_order_keeps_its_own_ratio() -> None:
    # WO-2 has ratio 5: 60 - 60 = now. WO-1 follows the policy
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10)),
        _planned("WO-2", "2026-10-07", step("10", 10)),
    )
    answer = _release(shop, _policy(buffer_ratio=1.0), buffer_ratios={"WO-2": 5.0})
    assert _lists(answer) == {"release": ["WO-2"], "hold": ["WO-1"], "blocked": []}


def test_an_order_without_a_due_date_is_held_and_not_released() -> None:
    """A blank release date counts as early."""
    shop = snapshot(_planned("WO-1", None, step("10", 10)))
    answer = _release(shop, _policy(buffer_ratio=1.0))
    assert _lists(answer) == {"release": [], "hold": ["WO-1"], "blocked": []}
    assert (answer.hold[0].release_by, answer.hold[0].reason) == (None, "no_due_date")


# --- material ------------------------------------------------------------------------------------


@pytest.mark.parametrize("rule", ["at_order", "buffer_gate"])
@pytest.mark.parametrize(
    ("supply", "listed", "reason", "ready_on"),
    [
        ({"inventory": [_stock(5)]}, "release", None, None),
        ({"inventory": [_stock(4)]}, "blocked", "material_short", None),
        ({}, "blocked", "material_short", None),
        (
            {"purchase_lines": [_purchase("2026-10-06")]},
            "blocked",
            "material_late",
            "2026-10-06T00:00:00+00:00",
        ),
        ({"purchase_lines": [_purchase(None)]}, "blocked", "material_short", None),
        ({"purchase_lines": [_purchase("2026-10-06", 4)]}, "blocked", "material_short", None),
    ],
)
def test_no_rule_releases_an_order_without_its_material(
    rule: str, supply: Data, listed: str, reason: str | None, ready_on: str | None
) -> None:
    shop = snapshot(
        _planned("WO-1", "2026-10-05", step("10", 10), materials=_needs_steel()),
        items=_items(),
        **supply,
    )
    answer = _release(shop, _policy(rule, buffer_ratio=1.0))
    assert _lists(answer)[listed] == ["WO-1"]
    if listed == "blocked":
        (row,) = answer.blocked
        assert (row.reason, row.item, row.ready_on) == (reason, "steel", ready_on)


def test_material_for_a_later_step_blocks_too() -> None:
    steps = step("10", 4), step("20", 4)
    shop = snapshot(
        _planned("WO-1", "2026-10-05", *steps, materials=_needs_steel(op_id="20")), items=_items()
    )
    assert _lists(_release(shop, _policy(buffer_ratio=1.0)))["blocked"] == ["WO-1"]


def test_one_stock_is_not_promised_twice() -> None:
    orders = [
        _planned(f"WO-{n}", f"2026-10-0{n + 4}", step("10", 10), materials=_needs_steel())
        for n in (1, 2)
    ]
    shop = snapshot(*orders, items=_items(), inventory=[_stock(5)])
    lists = _lists(_release(shop, _policy("at_order", buffer_ratio=1.0)))
    assert (lists["release"], lists["blocked"]) == (["WO-1"], ["WO-2"])


@pytest.mark.parametrize(
    ("hours", "promised", "listed", "reason", "ready_on"),
    [
        # due in 60 h, ratio 1: the release date is 60 - 2 x hours from now
        (10, "2026-10-07", "hold", "before_release_date", None),  # steel at 36 h, date 40 h
        (12, "2026-10-07", "hold", "before_release_date", None),  # both at 36 h: in time
        (13, "2026-10-07", "blocked", "material_late", "2026-10-07T00:00:00+00:00"),  # date 34 h
        (10, "2026-10-08", "blocked", "material_late", "2026-10-08T00:00:00+00:00"),
        (10, None, "blocked", "material_short", None),
    ],
)
def test_material_that_misses_the_release_date_is_named_early(
    hours: float, promised: str | None, listed: str, reason: str, ready_on: str | None
) -> None:
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", hours), materials=_needs_steel()),
        items=_items(),
        purchase_lines=[_purchase(promised)] if promised else [],
    )
    answer = _release(shop, _policy(buffer_ratio=1.0))
    expected: dict[str, list[str]] = {"release": [], "hold": [], "blocked": []}
    assert _lists(answer) == {**expected, listed: ["WO-1"]}
    (row,) = getattr(answer, listed)
    assert (row.reason, row.ready_on) == (reason, ready_on)
    assert row.release_by is not None and row.release_by > NOW


def test_on_hold_comes_before_missing_material() -> None:
    late = _planned("WO-1", "2026-10-05", step("10", 10), materials=_needs_steel(), hold=True)
    answer = _release(snapshot(late, items=_items()), _policy(buffer_ratio=1.0))
    assert [(row.order, row.reason) for row in answer.hold] == [("WO-1", "on_hold")]
    assert answer.blocked == ()


@pytest.mark.parametrize(
    ("promised", "listed", "reason"),
    [(None, "blocked", "material_short"), ("2026-10-08", "hold", "no_due_date")],
)
def test_without_a_due_date_only_a_shortage_blocks(
    promised: str | None, listed: str, reason: str
) -> None:
    """There is no release date that a purchase could miss."""
    shop = snapshot(
        _planned("WO-1", None, step("10", 10), materials=_needs_steel()),
        items=_items(),
        purchase_lines=[_purchase(promised)] if promised else [],
    )
    (row,) = getattr(_release(shop, _policy(buffer_ratio=1.0)), listed)
    assert (row.order, row.reason) == ("WO-1", reason)


def test_the_horizon_does_not_hide_a_blocked_order() -> None:
    # release date 40 h, after a horizon of 24 h
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10), materials=_needs_steel()), items=_items()
    )
    answer = _release(shop, _policy(buffer_ratio=1.0), horizon_days=1)
    assert _lists(answer) == {"release": [], "hold": [], "blocked": ["WO-1"]}


# --- which orders --------------------------------------------------------------------------------


def test_at_order_releases_every_order_that_has_its_material() -> None:
    shop = snapshot(
        _planned("WO-1", "2026-12-01", step("10", 1)), _planned("WO-2", None, step("10", 1))
    )
    answer = _release(shop, _policy("at_order", buffer_ratio=1.0))
    assert _lists(answer) == {"release": ["WO-1", "WO-2"], "hold": [], "blocked": []}
    assert {(row.release_by, row.reason) for row in answer.release} == {(None, "at_order")}


@pytest.mark.parametrize("rule", ["at_order", "buffer_gate"])
@pytest.mark.parametrize("stopped", [{"hold": True}, {"status": "on_hold"}])
def test_an_order_on_hold_is_never_released(rule: str, stopped: Data) -> None:
    shop = snapshot(_planned("WO-1", "2026-10-05", step("10", 10), **stopped))
    answer = _release(shop, _policy(rule, buffer_ratio=1.0))
    assert _lists(answer) == {"release": [], "hold": ["WO-1"], "blocked": []}
    assert answer.hold[0].reason == "on_hold"


@pytest.mark.parametrize("status", ["released", "in_process", "complete", "closed", "cancelled"])
def test_only_orders_that_wait_for_release_are_listed(status: str) -> None:
    shop = snapshot(
        _planned("WO-1", "2026-10-05", step("10", 10), status=status),
        _planned("WO-2", "2026-10-05", step("10", 10)),
    )
    answer = _release(shop, _policy(buffer_ratio=1.0))
    assert _lists(answer) == {"release": ["WO-2"], "hold": [], "blocked": []}


def test_the_horizon_leaves_out_later_holds_only() -> None:
    # ratio 1: WO-1 at 40 h, WO-2 at 48 h (the edge), WO-3 at 50 h, WO-4 has no date
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10)),
        _planned("WO-2", "2026-10-07", step("10", 6)),
        _planned("WO-3", "2026-10-07", step("10", 5)),
        _planned("WO-4", None, step("10", 5)),
    )
    policy = _policy(buffer_ratio=1.0)
    assert _numbers(_release(shop, policy, horizon_days=2).hold) == ["WO-1", "WO-2", "WO-4"]
    assert _numbers(_release(shop, policy).hold) == ["WO-1", "WO-2", "WO-3", "WO-4"]


def test_rows_go_by_release_date_then_by_order_number_as_a_number() -> None:
    shop = snapshot(
        _planned("WO-10", "2026-10-07", step("10", 5)),
        _planned("WO-9", "2026-10-07", step("10", 5)),
        _planned("WO-11", "2026-10-07", step("10", 10)),
    )
    answer = _release(shop, _policy(buffer_ratio=1.0))
    assert _numbers(answer.hold) == ["WO-11", "WO-9", "WO-10"]


# --- no ratio, source ----------------------------------------------------------------------------


@pytest.mark.parametrize("rule", ["at_order", "buffer_gate"])
def test_without_a_ratio_the_release_list_is_refused_by_name(rule: str) -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    answer = _release(shop, _policy(rule))
    assert answer.status == "refused"
    assert [issue.code for issue in answer.issues] == ["buffer_ratio_missing"]
    assert (answer.release, answer.hold, answer.blocked) == ((), (), ())
    # The message says what to do, by the names of the two settings.
    message = answer.issues[0].message
    assert "flow_control.buffer_ratio" in message
    assert "flow_control.shipping_buffer_hours" in message


def test_a_ratio_on_one_order_does_not_cover_the_others() -> None:
    shop = snapshot(
        _planned("WO-1", "2026-10-07", step("10", 10)),
        _planned("WO-2", "2026-10-07", step("10", 10)),
    )
    policy = _policy()
    partly = _release(shop, policy, buffer_ratios={"WO-2": 1.0})
    assert [(i.code, i.record) for i in partly.issues] == [("buffer_ratio_missing", "WO-1")]
    assert partly.status == "refused"
    full = _release(shop, policy, buffer_ratios={"WO-1": 1.0, "WO-2": 1.0})
    assert full.status == "answered"


@pytest.mark.parametrize("ratio", [0.0, -1.0, float("nan"), float("inf")])
def test_a_ratio_of_an_order_follows_the_limits_of_the_policy(ratio: float) -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    answer = _release(shop, _policy(buffer_ratio=1.0), buffer_ratios={"WO-1": ratio})
    assert answer.status == "refused"
    assert [(i.code, i.record) for i in answer.issues] == [("buffer_ratio_invalid", "WO-1")]


def test_a_snapshot_with_a_hard_problem_is_refused_and_not_guessed() -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10, center="GONE")))
    answer = _release(shop, _policy(buffer_ratio=1.0))
    assert answer.status == "refused"
    assert "unknown_work_center" in [issue.code for issue in answer.issues]


def test_the_answer_carries_its_source_and_repeats_exactly() -> None:
    shop = snapshot(_planned("WO-1", "2026-10-07", step("10", 10)))
    policy = _policy(buffer_ratio=1.0)
    answer = _release(shop, policy)
    assert answer.source.method == "release/buffer_gate"
    assert answer.source.as_of == NOW
    assert answer.source.policy == policy_ref(resolve(policy))
    assert _release(shop, policy).model_dump_json() == answer.model_dump_json()
    other = _release(shop, policy, buffer_ratios={"WO-1": 2.0})
    assert other.source.run_id != answer.source.run_id
