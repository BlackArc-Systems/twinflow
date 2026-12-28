"""`horizon.whole_seconds` on a machine with its own setup times, and the plan stored and back."""

from __future__ import annotations

from datetime import datetime

from _rows_shop import Row, center, order, policy, shop_rows, snapshot_of, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan

WIDTHS = {"WO-1": 10.0, "WO-2": 11.0, "WO-3": 13.0}
SETUPS = {
    "WC-1": {
        "id": "width-change",
        "terms": [{"kind": "abs_diff", "param": "width", "seconds_per_unit": 100.4}],
    }
}


def _shop() -> ErpSnapshot:
    """Three orders in due order, 100 min each at 90 percent, each of its own width."""
    rows = shop_rows(
        work_centers=[center(efficiency="90")],
        routing_steps=[step("RST-1", "RTG-1", 10, "100")],
        work_orders=[
            order(number, "RTG-1", f"2026-01-0{day}") for day, number in enumerate(WIDTHS, start=6)
        ],
    )
    data = snapshot_of(rows).model_dump(mode="json")
    for item in data["production_orders"]:
        item["operations"][0]["setup_params"] = {"width": WIDTHS[item["id"]]}
    return ErpSnapshot.model_validate(data)


def _policy(*, whole: bool) -> Row:
    return policy(
        setups={"functions": SETUPS},
        horizon={"whole_seconds": whole},
        reschedule={"frozen_hours": 72},
    )


def _setups(answer: PlanAnswer) -> dict[str, float]:
    assert answer.status == "planned", answer.issues
    return {
        row.order: (
            datetime.fromisoformat(row.setup_end) - datetime.fromisoformat(row.start)
        ).total_seconds()
        for row in answer.rows
    }


def test_each_setup_of_the_machine_rounds_up_to_a_whole_second() -> None:
    # 1 mm wider costs 100.4 s, 2 mm wider 200.8 s.
    exact, whole = (_setups(plan(_shop(), _policy(whole=on))) for on in (False, True))
    assert (exact["WO-2"], exact["WO-3"]) == (100.4, 200.8)
    assert (whole["WO-2"], whole["WO-3"]) == (101.0, 201.0)


def test_a_stored_plan_with_machine_setups_comes_back_frozen_and_nothing_moves() -> None:
    first = plan(_shop(), _policy(whole=True))
    data = first.model_dump(mode="json")
    for row in data["rows"]:  # a database that keeps whole seconds only
        for name in ("start", "setup_end", "finish"):
            row[name] = datetime.fromisoformat(row[name]).isoformat(timespec="seconds")
    stored = PlanAnswer.model_validate(data)
    assert stored.rows == first.rows
    again = plan(_shop(), _policy(whole=True), previous_plan=stored)
    assert again.status == "planned", again.issues
    assert len(again.rows) == 3
    assert again.rows == first.rows
    assert again.released_from_frozen == ()
