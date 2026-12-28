"""The two planner switches of the builder: alternate machines and faster vendors.

* `ErpPolicy.use_alternates = false` keeps an op on its lowest-`preference` machines (every
  machine tied at that level stays). A preferred machine that is inactive blocks the build
  with `no_active_option`; an alternate is never used in silence. Work already running on an
  alternate stays there: the switch plans new work, it does not move work off a machine.
* `ErpPolicy.vendor_swap = "when_faster"` sends an outside op to the vendor with the shortest
  `lead_seconds` among `outside` and `outside_alternates`; a tie keeps the original, then the
  smallest vendor id. `BuildResult.vendor_swaps` names every op that was moved. Work already
  at the vendor (`in_process`) is not moved.
"""

from __future__ import annotations

from typing import Any

import pytest
from _factories import lineage
from pydantic import ValidationError

from twinflow.erp.build import (
    BuildResult,
    RushOrder,
    VendorSwap,
    build_problem_from_erp,
    build_rush_job,
    rush_vendor_swaps,
)
from twinflow.erp.profile import PlanningProfile, load_planning_profile
from twinflow.erp.schema import MAX_OUTSIDE_ALTERNATES, ErpSnapshot, RoutingOperation
from twinflow.scheduling import Job, Operation

Data = dict[str, Any]
DAY = 86_400.0
PROGRESS = ("status", "current_machine_id", "qty_remaining")  # an order has these, a routing not
PREFERRED_ONLY = load_planning_profile("[erp]\nuse_alternates = false\n")
DEFAULT = load_planning_profile("")
SWAP = load_planning_profile('[erp]\nvendor_swap = "when_faster"\n')


def _option(machine: str | None, preference: int, center: str = "CUT") -> Data:
    return {
        "work_center_id": center,
        "machine_id": machine,
        "setup_seconds": 0.0,
        "run_seconds_per_unit": 1.0,
        "preference": preference,
        "lineage": lineage("option", machine or center, str(preference)),
    }


def _step(op_id: str, options: list[Data], **fields: Any) -> Data:
    return {
        "op_id": op_id,
        "sequence": int(op_id),
        "work_center_id": "CUT",
        "options": options,
        "setup_params": {},
        "queue_seconds": 0.0,
        "move_seconds": 0.0,
        "lineage": lineage("step", op_id),
        **fields,
    }


def _order(order_id: str, steps: list[Data]) -> Data:
    progress = {
        "status": "pending",
        "qty_to_produce": 10.0,
        "qty_complete": 0.0,
        "qty_scrapped": 0.0,
        "qty_remaining": 10.0,
    }
    return {
        "id": order_id,
        "order_type": "MO",
        "item_id": "PART",
        "quantity": 10.0,
        "status": "released",
        "rush": False,
        "hold": False,
        "due_date": "2026-10-30",
        "sales_links": [],
        "operations": [{**progress, **step} for step in steps],
        "materials": [],
        "lineage": lineage("order", order_id),
    }


def _snapshot(*orders: list[Data], inactive: tuple[str, ...] = ()) -> ErpSnapshot:
    machines = [("M1", "CUT"), ("M2", "CUT"), ("M3", "CUT"), ("S1", "SAW")]
    empty: tuple[str, ...] = ("boms", "calendars", "labor_pools", "sales_order_lines")
    empty += ("customers", "purchase_lines", "inventory", "source_issues")
    return ErpSnapshot.model_validate(
        {
            "schema_version": "twinflow.erp/1",
            "as_of": "2026-10-12T05:00:00-05:00",
            "plant_timezone": "America/Chicago",
            "source": {
                "system": "hand",
                "instance": "test",
                "extractor": "test",
                "extractor_version": "1",
                "generation": None,
            },
            "items": [{"id": "PART", "uom": "EA", "attributes": {}, "lineage": lineage("item")}],
            "routings": [
                {
                    "id": "R1",
                    "item_id": "PART",
                    "operations": [
                        {k: v for k, v in step.items() if k not in PROGRESS} for step in orders[0]
                    ],
                    "lineage": lineage("routing"),
                }
            ],
            "work_centers": [
                {"id": center, "attributes": {}, "lineage": lineage("center", center)}
                for center in ("CUT", "SAW")
            ],
            "machines": [
                {
                    "id": machine,
                    "work_center_id": center,
                    "active": machine not in inactive,
                    "lineage": lineage("machine", machine),
                }
                for machine, center in machines
            ],
            "vendors": [{"id": f"V{k}", "lineage": lineage("vendor", f"V{k}")} for k in (1, 2, 3)],
            "production_orders": [_order(f"O{k}", steps) for k, steps in enumerate(orders, 1)],
            **{name: [] for name in empty},
        }
    )


def _operation(result: BuildResult, operation_id: str) -> Operation:
    assert result.request is not None, result.issues
    jobs = result.request.problem.jobs
    return next(op for job in jobs for op in job.operations if op.id == operation_id)


def _machines(result: BuildResult, operation_id: str = "O1:10") -> list[str]:
    return [option.machine_id for option in _operation(result, operation_id).options]


def _codes(result: BuildResult) -> list[tuple[str, str]]:
    return [(found.severity, found.code) for found in result.issues]


# --- use_alternates -----------------------------------------------------------------------------

THREE_WAYS = [_option("M1", 1), _option("M2", 1), _option("M3", 2), _option("S1", 3, "SAW")]


def test_alternates_off_keeps_every_machine_tied_at_the_best_level() -> None:
    snapshot = _snapshot([_step("10", THREE_WAYS)])
    assert _machines(build_problem_from_erp(snapshot, DEFAULT)) == ["M1", "M2", "M3", "S1"]
    assert _machines(build_problem_from_erp(snapshot, PREFERRED_ONLY)) == ["M1", "M2"]


def test_alternates_off_keeps_a_whole_preferred_center() -> None:
    snapshot = _snapshot([_step("10", [_option(None, 0), _option("S1", 1, "SAW")])])
    assert _machines(build_problem_from_erp(snapshot, PREFERRED_ONLY)) == ["M1", "M2", "M3"]


def test_alternates_off_with_one_tied_machine_down_uses_the_other() -> None:
    snapshot = _snapshot([_step("10", THREE_WAYS)], inactive=("M1",))
    result = build_problem_from_erp(snapshot, PREFERRED_ONLY)
    assert _machines(result) == ["M2"]
    assert ("soft", "inactive_machine_option") in _codes(result)


def test_alternates_off_with_the_preferred_machine_down_blocks_and_names_it() -> None:
    snapshot = _snapshot([_step("10", [_option("M1", 0), _option("M2", 1)])], inactive=("M1",))
    assert _machines(build_problem_from_erp(snapshot, DEFAULT)) == ["M2"]
    result = build_problem_from_erp(snapshot, PREFERRED_ONLY)
    assert result.status == "blocked"
    found = next(issue for issue in result.issues if issue.code == "no_active_option")
    assert found.severity == "hard"
    assert found.path == "$.production_orders[0].operations[0]"
    assert "alternate" in found.message


def test_alternates_off_applies_to_a_rush_job() -> None:
    options = [_option("M1", 0), _option("M2", 1)]
    rush = RushOrder.model_validate(
        {"order_id": "RUSH", "item_id": "PART", "quantity": 1, "due": "2026-10-20T00:00:00Z"}
    )
    job = build_rush_job(_snapshot([_step("10", options)]), PREFERRED_ONLY, rush)
    assert isinstance(job, Job)
    assert [option.machine_id for option in job.operations[0].options] == ["M1"]
    down = build_rush_job(_snapshot([_step("10", options)], inactive=("M1",)), PREFERRED_ONLY, rush)
    assert isinstance(down, tuple)
    assert [found.code for found in down] == ["no_active_option"]


@pytest.mark.parametrize("inactive", [(), ("M1",)])
def test_work_already_running_on_an_alternate_stays_there(inactive: tuple[str, ...]) -> None:
    running = {"status": "in_process", "current_machine_id": "M2", "qty_remaining": 4.0}
    step = _step("10", [_option("M1", 0), _option("M2", 1)], **running)
    result = build_problem_from_erp(_snapshot([step], inactive=inactive), PREFERRED_ONLY)
    status = _operation(result, "O1:10").status
    assert (status.state, status.machine_id, status.remaining_seconds) == ("in_progress", "M2", 4.0)


def test_running_work_with_no_named_machine_is_not_guessed_onto_an_alternate() -> None:
    step = _step("10", [_option("M1", 0), _option("M2", 1)], status="in_process")
    snapshot = _snapshot([step], [step])
    result = build_problem_from_erp(snapshot, PREFERRED_ONLY)
    assert _operation(result, "O1:10").status.machine_id == "M1"
    assert _operation(result, "O2:10").status.state == "pending"
    assert _machines(result, "O2:10") == ["M1"]


# --- vendor_swap --------------------------------------------------------------------------------


def _outside(lead: float, *alternates: tuple[str, float], **fields: Any) -> list[Data]:
    """Cut, send out, cut again: the outside lead is the lag before the last step."""
    plating = _step(
        "20",
        [],
        outside={"vendor_id": "V2", "lead_seconds": lead},
        outside_alternates=[{"vendor_id": v, "lead_seconds": s} for v, s in alternates],
        **fields,
    )
    return [_step("10", [_option("M1", 0)]), plating, _step("30", [_option("M1", 0)])]


def _lag(result: BuildResult) -> float:
    return _operation(result, "O1:30").predecessors[0].min_lag


def test_vendor_swap_is_off_by_default() -> None:
    result = build_problem_from_erp(_snapshot(_outside(5 * DAY, ("V3", 2 * DAY))), DEFAULT)
    assert _lag(result) == 5 * DAY
    assert result.vendor_swaps == ()


def test_when_faster_takes_the_shortest_lead_and_says_so() -> None:
    steps = _outside(5 * DAY, ("V1", 3 * DAY), ("V3", 2 * DAY))
    result = build_problem_from_erp(_snapshot(steps), SWAP)
    assert _lag(result) == 2 * DAY
    assert result.vendor_swaps == (
        VendorSwap(
            operation_id="O1:20",
            from_vendor_id="V2",
            to_vendor_id="V3",
            from_lead_seconds=5 * DAY,
            to_lead_seconds=2 * DAY,
        ),
    )


def test_a_tie_keeps_the_original_vendor() -> None:
    result = build_problem_from_erp(_snapshot(_outside(2 * DAY, ("V1", 2 * DAY))), SWAP)
    assert _lag(result) == 2 * DAY
    assert result.vendor_swaps == ()


def test_a_tie_between_alternates_takes_the_smaller_vendor_id() -> None:
    steps = _outside(5 * DAY, ("V3", DAY), ("V1", DAY))
    result = build_problem_from_erp(_snapshot(steps), SWAP)
    assert [swap.to_vendor_id for swap in result.vendor_swaps] == ["V1"]


@pytest.mark.parametrize("status", ["in_process", "complete"])
def test_work_already_at_or_back_from_the_vendor_is_not_swapped(status: str) -> None:
    steps = _outside(5 * DAY, ("V3", DAY), status=status)
    result = build_problem_from_erp(_snapshot(steps), SWAP)
    assert _lag(result) == (5 * DAY if status == "in_process" else 0.0)
    assert result.vendor_swaps == ()


def test_vendor_swap_applies_to_a_rush_job_and_is_named() -> None:
    snapshot = _snapshot(_outside(5 * DAY, ("V3", DAY)))
    rush = RushOrder.model_validate(
        {"order_id": "RUSH", "item_id": "PART", "quantity": 1, "due": "2026-10-20T00:00:00Z"}
    )
    job = build_rush_job(snapshot, SWAP, rush)
    assert isinstance(job, Job)
    assert job.operations[1].predecessors[0].min_lag == DAY
    swaps = rush_vendor_swaps(snapshot, SWAP, rush)
    assert [(s.operation_id, s.from_vendor_id, s.to_vendor_id) for s in swaps] == [
        ("RUSH:20", "V2", "V3")
    ]
    assert rush_vendor_swaps(snapshot, DEFAULT, rush) == ()


@pytest.mark.parametrize("profile", [DEFAULT, SWAP])
def test_an_unknown_alternate_vendor_is_reported_like_the_main_one(
    profile: PlanningProfile,
) -> None:
    result = build_problem_from_erp(_snapshot(_outside(DAY, ("V1", DAY), ("V9", DAY))), profile)
    found = [issue for issue in result.issues if issue.code == "unknown_vendor"]
    assert {(issue.severity, issue.path) for issue in found} == {
        ("soft", "$.routings[0].operations[1].outside_alternates[1].vendor_id"),
        ("soft", "$.production_orders[0].operations[1].outside_alternates[1].vendor_id"),
    }


def test_alternates_need_an_outside_process() -> None:
    step = _step(
        "10", [_option("M1", 0)], outside_alternates=[{"vendor_id": "V1", "lead_seconds": 1}]
    )
    with pytest.raises(ValidationError, match="outside_alternates"):
        RoutingOperation.model_validate(step)


def test_the_alternate_list_is_bounded() -> None:
    entry = {"vendor_id": "V1", "lead_seconds": 1}
    outside = {"vendor_id": "V2", "lead_seconds": 1}
    most = [entry] * MAX_OUTSIDE_ALTERNATES
    RoutingOperation.model_validate(_step("10", [], outside=outside, outside_alternates=most))
    with pytest.raises(ValidationError, match="too_long"):
        RoutingOperation.model_validate(
            _step("10", [], outside=outside, outside_alternates=[*most, entry])
        )
