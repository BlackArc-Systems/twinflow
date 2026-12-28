"""A part that nobody has ordered yet, as the promise date reads it (Drumbeat COMP-007).

`quote_route` turns a standard routing and a quantity into a `FlowJob`, by the same rules as an
open order (`flow_jobs`). `missing_material` shares out stock and purchases as the plan does, with
the new part behind every open order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from twinflow.erp._checks import issue, no_active_option
from twinflow.erp._jobs import job_heads, jobs_order
from twinflow.erp._operations import build_shop_index, processing_options
from twinflow.erp._routes import route_issues, seconds_under
from twinflow.erp.flow_jobs import flow_shop, flow_steps
from twinflow.erp.issues import ErpIssue
from twinflow.erp.materials import material_ready_times
from twinflow.erp.profile import ErpPolicy
from twinflow.erp.schema import (
    ErpSnapshot,
    MaterialRequirement,
    OrderOperation,
    ProductionOrder,
    Routing,
)
from twinflow.scheduling import FlowJob, FlowStep, MissingItem, Problem

__all__ = ["Material", "Quote", "missing_material", "quote_route"]


@dataclass(frozen=True)
class Quote:
    """The part as a job.

    `drum_speeds` holds the drum machines that can do all its drum work, each with its speed next
    to the machine that the job's times are for. `centers` are the plant centers it visits.
    `never_pauses`: a step may not stop at a closed time, which a promise date does not know.
    """

    job: FlowJob
    drum_speeds: Mapping[str, float]
    visits_drum: bool
    centers: tuple[str, ...]
    never_pauses: bool


@dataclass(frozen=True)
class Material:
    """What is not in stock now, and the items whose bill counts in another unit than stock.

    `has_bill` is False when the item has no bill of material, so nothing could be checked.
    """

    missing: tuple[MissingItem, ...]
    other_units: tuple[str, ...]
    has_bill: bool


def quote_route(
    snapshot: ErpSnapshot,
    policy: ErpPolicy,
    problem: Problem,
    routing: Routing,
    quantity: float,
    drum: str,
    ratio: float | None,
) -> Quote | tuple[ErpIssue, ...]:
    """The quote, or why the routing cannot be planned. `problem` is built from `snapshot`."""
    wrong = _route_issues(snapshot, policy, routing)
    if wrong:
        return wrong
    order = _order(routing, quantity, ())
    steps = tuple(flow_steps(order.operations, flow_shop(snapshot, policy, problem)))
    plant = [op for op in routing.operations if op.outside is None]
    return Quote(
        job=FlowJob(job_id=order.id, due=None, steps=steps, buffer_ratio=ratio),
        drum_speeds=_drum_speeds(snapshot, policy, order, steps, drum),
        visits_drum=any(op.work_center_id == drum for op in plant),
        centers=tuple(sorted({op.work_center_id for op in plant})),
        never_pauses=any(
            (policy.shift_crossing_default if op.batch is None else policy.batch_shift_crossing)
            == "forbid"
            for op in plant
        ),
    )


def missing_material(
    snapshot: ErpSnapshot, policy: ErpPolicy, routing: Routing, quantity: float
) -> Material:
    """The material of the item's bill (the smallest id) that open orders leave uncovered now.

    An item without a bill of material misses nothing, and `has_bill` says so.
    """
    bills = [bom for bom in snapshot.boms if bom.item_id == routing.item_id]
    lines = min(bills, key=lambda bom: bom.id).lines if bills else ()
    units = {item.id: item.uom for item in snapshot.items}
    known = [line for line in lines if units.get(line.item_id, line.uom) == line.uom]
    needs = tuple(
        MaterialRequirement(
            item_id=line.item_id,
            qty_required=line.qty_per * quantity,
            qty_issued=0.0,
            lineage=routing.lineage,
        )
        for line in known
    )
    order = _order(routing, quantity, needs, _new_number(snapshot))
    shop = snapshot.model_copy(
        update={"production_orders": (*snapshot.production_orders, order), "digest": None}
    )
    last = [*jobs_order(job_heads(snapshot, policy), policy), order.id]
    missing = material_ready_times(shop, last, policy).missing.get((order.id, None), ())
    # Two lines of one item: the one that waits longest holds for both.
    longest: dict[str, MissingItem] = {}
    for item in missing:
        before = longest.get(item.item, item)
        longest[item.item] = item if before.ready is not None else before
    return Material(
        missing=tuple(longest[item] for item in sorted(longest)),
        other_units=tuple(sorted({line.item_id for line in lines if line not in known})),
        has_bill=bool(bills),
    )


def _route_issues(
    snapshot: ErpSnapshot, policy: ErpPolicy, routing: Routing
) -> tuple[ErpIssue, ...]:
    path = "$.routings"
    operations = routing.operations
    if not operations:
        return (issue("no_routing", path, routing.lineage),)
    if len({op.op_id for op in operations}) < len(operations):
        return (issue("duplicate_key", path, routing.lineage),)
    shop = build_shop_index(snapshot, policy)
    closed = (
        no_active_option(path, op.lineage, policy.use_alternates)
        for op in operations
        if op.outside is None and not processing_options(op, shop)
    )
    return (*route_issues(operations, path, routing.lineage), *closed)


def _order(
    routing: Routing,
    quantity: float,
    materials: tuple[MaterialRequirement, ...],
    number: str = "quote",
) -> ProductionOrder:
    """The routing as an order that has not started."""
    progress = {
        "status": "pending",
        "qty_to_produce": quantity,
        "qty_complete": 0.0,
        "qty_scrapped": 0.0,
        "qty_remaining": quantity,
    }
    return ProductionOrder(
        id=number,
        order_type="quote",
        item_id=routing.item_id,
        quantity=quantity,
        status="planned",
        rush=False,
        hold=False,
        sales_links=(),
        operations=tuple(
            OrderOperation.model_validate({**op.model_dump(), **progress})
            for op in routing.operations
        ),
        materials=materials,
        lineage=routing.lineage,
    )


def _new_number(snapshot: ErpSnapshot) -> str:
    taken = {order.id for order in snapshot.production_orders}
    number = "quote"
    while number in taken:
        number += "~"
    return number


def _drum_speeds(
    snapshot: ErpSnapshot,
    policy: ErpPolicy,
    order: ProductionOrder,
    steps: tuple[FlowStep, ...],
    drum: str,
) -> dict[str, float]:
    """Time of the job's drum work over its time on each machine that can do all of it."""
    shop = replace(build_shop_index(snapshot, policy), setup_centers=frozenset())
    at_drum = [op for op in order.operations if op.outside is None and op.work_center_id == drum]
    seconds = [
        {
            option.machine_id: seconds_under(
                policy, option.fixed_seconds + order.quantity * option.unit_seconds
            )
            for option in processing_options(op, shop)
            if shop.machines[option.machine_id].work_center_id == drum
        }
        for op in at_drum
    ]
    if not seconds:
        return {}
    able = set(seconds[0]).intersection(*seconds[1:])
    counted = sum(step.run_seconds for step in steps if step.center_id == drum)
    totals = {machine: sum(found[machine] for found in seconds) for machine in sorted(able)}
    return {machine: counted / total if total else 1.0 for machine, total in totals.items()}
