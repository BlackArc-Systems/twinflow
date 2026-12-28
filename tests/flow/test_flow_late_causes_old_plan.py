"""Late causes on a plan that was stored before plans recorded their known delays.

`Evidence.delays` is None on such a plan and a tuple, maybe empty, on every new one. Without
delays the engine knows only sums. It cannot tell material from a release date, or vendor time
from queue time, so it says `unexplained` and names no record.

`AS_OF` is noon, and an order due today has 12 h left.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import Data, daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import Evidence, PlanAnswer
from twinflow.flow.explain import Explanation, explain_late
from twinflow.flow.plan import plan

EDD: dict[str, Any] = {"id": "shop", "version": 1, "solvers": {"daily": ["edd"]}}
TODAY = "2026-10-05"
MACHINES = {"PRESS-1": "PRESS", "PACK-1": "PACK"}
Chain = list[tuple[str, str | None, str]]


def _old_plan(shop: ErpSnapshot) -> PlanAnswer:
    """A plan whose stored evidence comes from before the field existed."""
    answer = plan(shop, EDD)
    assert answer.evidence is not None
    stored = answer.evidence.model_dump(mode="json")
    assert "delays" in stored, "a new plan must store its known delays"
    del stored["delays"]
    old = Evidence.model_validate(stored)
    assert old.delays is None
    return answer.model_copy(update={"evidence": old})


def _explained(shop: ErpSnapshot, number: str = "WO-1") -> Explanation:
    explanation = explain_late(_old_plan(shop), number, EDD)
    assert explanation.status == "explained"
    return explanation


def _chain(explanation: Explanation) -> Chain:
    return [(link.cause, link.record, link.hours) for link in explanation.chain]


def _coating(number: str) -> Data:
    outside = {"vendor_id": "V-1", "lead_seconds": 86_400.0}
    return step(number, 0, options=[], outside=outside)


def _late_steel() -> ErpSnapshot:
    """The steel for WO-1 comes on PO-7 at midnight, 12 h from now."""
    need = {
        "item_id": "steel",
        "qty_required": 5.0,
        "qty_issued": 0.0,
        "lineage": {"table": "Material", "key": ["steel"]},
    }
    bought = {
        "order_type": "PO",
        "order_nbr": "PO-7",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "qty_ordered": 5.0,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": "2026-10-06",
        "receipts": [],
        "lineage": {"table": "Purchase", "key": ["PO-7", "1"]},
    }
    items = [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]
    late = order("WO-1", TODAY, step("10", 4), materials=[need])
    return snapshot(late, items=items, purchase_lines=[bought])


def _dated() -> ErpSnapshot:
    """WO-1 has its material, and a release date 12 h from now."""
    return snapshot(order("WO-1", TODAY, step("10", 4), release_date="2026-10-06"))


def _vendor_between() -> ErpSnapshot:
    """1 h to move, 24 h at the vendor and 2 h of queue between two steps."""
    route = (
        step("10", 2, move_seconds=3600.0),
        _coating("20"),
        step("30", 1, "PACK", queue_seconds=7200.0),
    )
    return snapshot(order("WO-1", TODAY, *route), machines=MACHINES)


def _vendor_last() -> ErpSnapshot:
    return snapshot(order("WO-1", TODAY, step("10", 2), _coating("20")))


def _press_queue() -> ErpSnapshot:
    """WO-1 is due first and holds the press for 8 h; WO-2 needs it for 6 h."""
    return snapshot(order("WO-1", "2026-10-04", step("10", 8)), order("WO-2", TODAY, step("10", 6)))


# --- what an old plan can not tell apart ------------------------------------------------------


@pytest.mark.parametrize("shop", [_late_steel(), _dated()], ids=["material", "release date"])
def test_a_release_wait_names_no_record_and_leaves_both_causes_open(shop: ErpSnapshot) -> None:
    explanation = _explained(shop)
    assert _chain(explanation) == [("unexplained", None, "12.000")]
    text = explanation.chain[0].text
    assert text.startswith("Step 10 of WO-1 waited 12.00 hours ")
    assert "release" in text and "material" in text
    assert "PO-7" not in text


def test_a_wait_between_two_steps_is_one_sum_with_no_vendor_named() -> None:
    explanation = _explained(_vendor_between())
    # 1 + 24 + 2 = 27 h
    assert _chain(explanation) == [("unexplained", None, "27.000")]
    text = explanation.chain[0].text
    assert text.startswith("Step 30 of WO-1 waited 27.00 hours ")
    assert all(part in text for part in ("move", "queue", "outside"))
    assert "V-1" not in text and "PACK" not in text


def test_vendor_time_after_the_last_step_is_not_shown() -> None:
    # 24 h come off the due date: due 12 h ago, ends at 2 h, so 14 h or 0.583 days late
    explanation = _explained(_vendor_last())
    assert explanation.chain == ()
    assert explanation.days_late == "0.583"


# --- what an old plan can still prove ---------------------------------------------------------


def test_a_job_ahead_is_still_named() -> None:
    explanation = _explained(_press_queue(), "WO-2")
    assert _chain(explanation) == [("job_ahead", "WO-1", "8.000")]
    assert explanation.chain[0].text == (
        "Step 10 of WO-2 waited 8.00 hours for PRESS-1, which ran step 10 of WO-1."
    )


def test_a_closed_machine_is_still_named() -> None:
    shop = snapshot(order("WO-1", TODAY, step("10", 2)), calendar=daily_hours(13, 17))
    assert _chain(_explained(shop)) == [("calendar", "PRESS-1", "1.000")]


def test_known_and_unknown_waits_stand_side_by_side() -> None:
    # WO-2 waits 8 h for the press, runs 1 h, then queues 3 h at the packing center
    route = step("10", 1), step("20", 1, "PACK", queue_seconds=10_800.0)
    shop = snapshot(
        order("WO-1", "2026-10-04", step("10", 8)),
        order("WO-2", TODAY, *route),
        machines=MACHINES,
    )
    assert _chain(_explained(shop, "WO-2")) == [
        ("unexplained", None, "3.000"),
        ("job_ahead", "WO-1", "8.000"),
    ]


# --- new plans --------------------------------------------------------------------------------


def test_a_new_plan_with_no_known_delay_has_an_empty_tuple_and_names_the_job_ahead() -> None:
    answer = plan(_press_queue(), EDD)
    assert answer.evidence is not None
    assert answer.evidence.delays == ()
    assert _chain(explain_late(answer, "WO-2", EDD)) == [("job_ahead", "WO-1", "8.000")]


@pytest.mark.parametrize(
    "shop",
    [_press_queue(), _late_steel(), _dated(), _vendor_between(), _vendor_last()],
    ids=["no delay", "material", "release date", "vendor between", "vendor last"],
)
@pytest.mark.parametrize("drum", [None, "PRESS"])
def test_a_new_plan_always_records_its_delays(shop: ErpSnapshot, drum: str | None) -> None:
    policy = {
        **EDD,
        "solvers": {"daily": ["edd"], "drum": ["edd"]},
        "constraints": {"drum_center": drum},
    }
    answer = plan(shop, policy)
    assert answer.status == "planned", answer.issues
    assert answer.evidence is not None
    assert isinstance(answer.evidence.delays, tuple)
