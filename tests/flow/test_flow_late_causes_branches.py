"""Late causes on a route with two branches: only the branch that holds a step is blamed.

Step 40 (1 h at PACK, 2 h of queue) follows step 10 (at CUT) and step 20 (at PRESS). Both start
now, at noon, each on its own machine. Step 20 goes through vendor V-1. Step 10 goes straight to
step 40, or through vendor V-2. The order is due today, so it has 12 h.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import Data, order, snapshot, step

from twinflow.flow.explain import Explanation, explain_late
from twinflow.flow.plan import plan

EDD: dict[str, Any] = {"id": "shop", "version": 1, "solvers": {"daily": ["edd"]}}
MACHINES = {"CUT-1": "CUT", "PRESS-1": "PRESS", "PACK-1": "PACK"}
HOUR = 3600.0


def _at_vendor(number: str, vendor: str, hours: float, after: str) -> Data:
    outside = {"vendor_id": vendor, "lead_seconds": hours * HOUR}
    return step(number, 0, options=[], outside=outside, predecessors=[after])


def _explained(
    *, step_10: float, step_20: float, v1: float, v2: float | None = None, move_10: float = 0.0
) -> Explanation:
    """All in hours. `v2` None sends step 10 straight to step 40."""
    route = [
        step("10", step_10, "CUT", predecessors=[], move_seconds=move_10 * HOUR),
        step("20", step_20, "PRESS", predecessors=[]),
        _at_vendor("30", "V-1", v1, after="20"),
    ]
    if v2 is not None:
        route.append(_at_vendor("35", "V-2", v2, after="10"))
    joined = ["10" if v2 is None else "35", "30"]
    route.append(step("40", 1, "PACK", predecessors=joined, queue_seconds=2 * HOUR))
    answer = plan(snapshot(order("WO-1", "2026-10-05", *route), machines=MACHINES), EDD)
    assert answer.status == "planned", answer.issues
    return explain_late(answer, "WO-1", EDD)


def _chain(explanation: Explanation) -> list[tuple[str, str | None, str]]:
    return [(link.cause, link.record, link.hours) for link in explanation.chain]


def test_the_vendor_of_the_other_branch_is_not_blamed() -> None:
    # Step 10: 20 h + 1 h move + 2 h queue = 23 h. Step 20: 2 + 6 at V-1 + 2 = 10 h
    explanation = _explained(step_10=20, move_10=1, step_20=2, v1=6)
    assert _chain(explanation) == [("queue", "PACK", "3.000")]
    assert "V-1" not in explanation.chain[0].text
    # Step 40 ends at 24 h, 12 h late
    assert explanation.days_late == "0.500"


def test_the_vendor_of_the_branch_that_holds_the_step_is_named() -> None:
    # Step 20: 20 + 6 at V-1 + 2 h queue = 28 h. Step 10: 2 + 1 + 2 = 5 h
    explanation = _explained(step_10=2, move_10=1, step_20=20, v1=6)
    assert sorted(_chain(explanation)) == [("queue", "PACK", "2.000"), ("vendor", "V-1", "6.000")]
    # Step 40 ends at 29 h, 17 h late: 17 / 24
    assert explanation.days_late == "0.708"


@pytest.mark.parametrize(
    ("hours", "vendor", "vendor_hours"),
    [
        # Step 10: 4 + 6 + 2 = 12 h. Step 20: 8 + 24 + 2 = 34 h
        ({"step_10": 4, "v2": 6, "step_20": 8, "v1": 24}, "V-1", "24.000"),
        # Step 10: 8 + 24 + 2 = 34 h. Step 20: 4 + 6 + 2 = 12 h
        ({"step_10": 8, "v2": 24, "step_20": 4, "v1": 6}, "V-2", "24.000"),
        # Step 10 ends last, but step 20 holds: 10 + 3 + 2 = 15 h against 8 + 24 + 2 = 34 h
        ({"step_10": 10, "v2": 3, "step_20": 8, "v1": 24}, "V-1", "24.000"),
    ],
    ids=["V-1 holds", "V-2 holds", "the step that ends last does not hold"],
)
def test_of_two_vendors_only_the_one_that_holds_the_step_is_named(
    hours: dict[str, float], vendor: str, vendor_hours: str
) -> None:
    chain = _chain(_explained(**hours))
    assert sorted(chain) == [("queue", "PACK", "2.000"), ("vendor", vendor, vendor_hours)]
