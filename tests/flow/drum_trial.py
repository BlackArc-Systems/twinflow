"""Compare drum solvers on made-up shops. Not a test; run it by hand:

    python tests/flow/drum_trial.py [shops] [goal]

Each shop has 30 orders, one press as the drum and shifts from 06:00 to 16:00. The rest of the
plan is made by `edd`. It prints the goal's value in hours for each shop, and the sum.
"""

from __future__ import annotations

import random
import sys

from _flow_shop import daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.plan import plan

ORDERS = 30
MACHINES = {"CUT-1": "CUT", "CUT-2": "CUT", "PRESS-1": "PRESS", "PACK-1": "PACK"}
DRUMS = ("none", "ortools", "atcs->beam", "beam", "forward_load", "gt_active", "atcs", "sb_wt")


def shop(seed: int) -> ErpSnapshot:
    pick = random.Random(seed)  # noqa: S311 - made-up work, not a secret
    orders = []
    for number in range(1, ORDERS + 1):
        due = f"2026-10-{pick.randint(6, 16):02d}"
        cut = step("10", pick.choice([0.5, 1, 2]), "CUT")
        press = step("20", pick.choice([1, 2, 3, 5, 6]), "PRESS")
        pack = step("30", pick.choice([0.5, 1, 2]), "PACK")
        orders.append(order(f"WO-{number:02d}", due, cut, press, pack, rush=pick.random() < 0.2))
    return snapshot(*orders, machines=MACHINES, calendar=daily_hours(6, 16))


def goal_hours(work: ErpSnapshot, drum: str, goal: str) -> float | None:
    """The goal's value in hours; None when the plan is refused."""
    on = drum != "none"
    policy = {
        "id": "trial",
        "version": 1,
        "objective": {"goal": {"mode": "lexicographic", "levels": [{"kind": goal}]}},
        "solvers": {"daily": ["edd"], "drum": [drum] if on else []},
        "constraints": {"drum_center": "PRESS" if on else None},
    }
    answer = plan(work, policy)
    return float(answer.metrics[goal]) / 3600 if answer.status == "planned" else None


def main() -> None:
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    goal = sys.argv[2] if len(sys.argv) > 2 else "weighted_tardiness"
    shops = [shop(seed) for seed in range(count)]
    for drum in DRUMS:
        values = [goal_hours(work, drum, goal) for work in shops]
        shown = " ".join("refused" if v is None else f"{v:.1f}" for v in values)
        total = "" if None in values else f"  sum {sum(v or 0.0 for v in values):.1f}"
        print(f"{drum:14}{shown}{total}", flush=True)


if __name__ == "__main__":
    main()
