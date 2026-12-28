"""Open orders as the engine's flow control reads them: buffers, material, waiting steps.

One `FlowJob` holds the whole route of an order, finished steps too and cancelled steps not:

* the time of a plant step is that of the fastest active machine (highest `efficiency`, then the
  lowest id) of its own center, with that machine's calendar. The standard setup time always
  counts, also at a center whose changeovers a setup function works out;
* a vendor step takes its lead time, in clock time;
* `wait_seconds` becomes a clock-time step of its own between a step and what follows it. A
  finished step has none left, and the wait after the last step is nobody's wait.

An order due after the calendars end counts as due at that end, and `far` says so.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace

from twinflow.erp._jobs import JobHead, job_heads, jobs_order
from twinflow.erp._operations import ShopIndex, build_shop_index, processing_options, swap_vendors
from twinflow.erp._routes import (
    is_live,
    kept_predecessors,
    live_predecessors,
    seconds_under,
    vendor_lead,
)
from twinflow.erp.build import FarDue, far_due
from twinflow.erp.calendars import expansion_seconds
from twinflow.erp.materials import material_ready_times
from twinflow.erp.profile import ErpPolicy
from twinflow.erp.schema import ErpSnapshot, OrderOperation, RoutingOperation
from twinflow.scheduling import CenterStep, FlowJob, FlowStep, MissingItem, Problem, WaitingOrder
from twinflow.scheduling.model import Interval

__all__ = [
    "FlowOrder",
    "FlowShop",
    "center_steps",
    "flow_orders",
    "flow_shop",
    "flow_steps",
    "waiting_orders",
]

Hours = tuple[Interval, ...] | None


@dataclass(frozen=True)
class FlowOrder:
    """An open order with its buffer data. `far` is set when it is due after the calendars end."""

    head: JobHead
    job: FlowJob
    far: FarDue | None


@dataclass(frozen=True)
class FlowShop:
    """The machines, and the hours the plan gives each active one (None: always open)."""

    index: ShopIndex
    hours: Mapping[str, Hours]
    policy: ErpPolicy


def flow_orders(
    snapshot: ErpSnapshot,
    policy: ErpPolicy,
    problem: Problem,
    buffer_ratios: Mapping[str, float],
    statuses: Collection[str],
) -> tuple[FlowOrder, ...]:
    """The open orders with one of `statuses`. `problem` is built from `snapshot` and `policy`."""
    shop = flow_shop(snapshot, policy, problem)
    return tuple(
        _flow_order(head, shop, buffer_ratios.get(head.order.id))
        for head in job_heads(snapshot, policy)
        if head.order.status in statuses
    )


def flow_shop(snapshot: ErpSnapshot, policy: ErpPolicy, problem: Problem) -> FlowShop:
    """The shop as `flow_steps` reads it. `problem` gives the hours of each machine."""
    calendars = {calendar.id: calendar.intervals for calendar in problem.calendars}
    hours = {
        machine.id: None if machine.calendar_id is None else calendars[machine.calendar_id]
        for machine in problem.machines
    }
    index = build_shop_index(snapshot, policy)
    index = replace(index, setup_centers=frozenset(), use_alternates=True)
    return FlowShop(index, hours, policy)


def waiting_orders(
    snapshot: ErpSnapshot,
    policy: ErpPolicy,
    orders: Iterable[FlowOrder],
    starts: Mapping[str, Mapping[str, float]],
) -> tuple[WaitingOrder, ...]:
    """The orders with the material that any of their steps still waits for.

    `starts` holds the planned drum steps of each order; it is empty without the rope.
    """
    missing = _missing_items(snapshot, policy)
    return tuple(
        WaitingOrder(
            job=order.job,
            on_hold=order.head.held,
            rush=order.head.order.rush,
            due_after_calendar=order.far is not None,
            missing=tuple(m for items in missing[order.job.job_id].values() for m in items),
            drum_starts=starts.get(order.job.job_id, {}),
        )
        for order in orders
    )


def center_steps(
    snapshot: ErpSnapshot, policy: ErpPolicy, orders: Iterable[FlowOrder], center: str
) -> tuple[tuple[FlowOrder, CenterStep], ...]:
    """Each step that runs at `center` or can run there now, with its order, by step sequence.

    Orders on hold have none. A step waits for the material of the whole order and its own.
    """
    missing = _missing_items(snapshot, policy)
    return tuple(
        (
            order,
            CenterStep(
                job=order.job,
                step=op.op_id,
                next_center=next_center,
                running=op.status == "in_process",
                missing=tuple(
                    item
                    for op_id in (None, op.op_id)
                    for item in missing[order.job.job_id].get(op_id, ())
                ),
            ),
        )
        for order in orders
        if not order.head.held
        for op, next_center in _steps_at(order.head.order.operations, center)
    )


def _missing_items(
    snapshot: ErpSnapshot, policy: ErpPolicy
) -> defaultdict[str, dict[str | None, tuple[MissingItem, ...]]]:
    """By order and step, with the stock shared out over every open order."""
    plan = material_ready_times(snapshot, jobs_order(job_heads(snapshot, policy), policy), policy)
    found: defaultdict[str, dict[str | None, tuple[MissingItem, ...]]] = defaultdict(dict)
    for (order_id, op_id), items in plan.missing.items():
        found[order_id][op_id] = items
    return found


def _steps_at(
    operations: tuple[OrderOperation, ...], center: str
) -> Iterator[tuple[OrderOperation, str | None]]:
    """The plant steps of `center` with nothing before them, each with the center after it."""
    before = live_predecessors(operations)
    route = sorted(operations, key=lambda op: (op.sequence, op.op_id))
    for op in route:
        if op.outside is not None or op.work_center_id != center or not is_live(op):
            continue
        if op.status != "in_process" and before[op.op_id]:
            continue
        after = next((later for later in route if op.op_id in before.get(later.op_id, ())), None)
        yield op, None if after is None or after.outside is not None else after.work_center_id


# --- one order ----------------------------------------------------------------------------------


def _flow_order(head: JobHead, shop: FlowShop, ratio: float | None) -> FlowOrder:
    far = far_due(head, shop.policy)
    due = None if head.due is None else head.due + head.walk.due_lead
    if far is not None:
        due = expansion_seconds(shop.policy)
    job = FlowJob(
        job_id=head.order.id,
        due=due,
        steps=tuple(flow_steps(head.order.operations, shop)),
        buffer_ratio=ratio,
    )
    return FlowOrder(head=head, job=job, far=far)


def flow_steps(route: Iterable[RoutingOperation], shop: FlowShop) -> Iterator[FlowStep]:
    """The route. A step that has a wait hands over to the steps behind it through that wait."""
    operations = swap_vendors(route, shop.policy)
    by_id = {op.op_id: op for op in operations}
    before = kept_predecessors(operations, lambda op: not _is_cancelled(op))
    followed = {previous for earlier in before.values() for previous in earlier}
    waits = {op_id: _wait(by_id[op_id], shop.policy) for op_id in followed}
    for op_id, earlier in before.items():
        links = tuple(f"{'wait' if waits[previous] else 'step'}:{previous}" for previous in earlier)
        yield _flow_step(by_id[op_id], links, shop)
        if waits.get(op_id):
            yield FlowStep(
                step_id=f"wait:{op_id}",
                center_id=None,
                vendor_seconds=waits[op_id],
                predecessors=(f"step:{op_id}",),
            )


def _is_cancelled(op: RoutingOperation) -> bool:
    return isinstance(op, OrderOperation) and op.status == "cancelled"


def _wait(op: RoutingOperation, policy: ErpPolicy) -> float:
    """The clock time after a plant step that is not finished."""
    if op.outside is not None or not is_live(op):
        return 0.0
    return seconds_under(policy, op.wait_seconds)


def _flow_step(op: RoutingOperation, links: tuple[str, ...], shop: FlowShop) -> FlowStep:
    step_id, live = f"step:{op.op_id}", is_live(op)
    if op.outside is not None:
        lead = vendor_lead((op,), shop.policy)
        return FlowStep(
            step_id=step_id,
            center_id=None,
            vendor_seconds=lead,
            done_share=0.0 if live else 1.0,
            predecessors=links,
        )
    quantity, done = _progress(op)
    seconds, hours = _machine_time(op, quantity, shop)
    return FlowStep(
        step_id=step_id,
        center_id=op.work_center_id,
        run_seconds=seconds_under(shop.policy, seconds),
        move_seconds=seconds_under(shop.policy, op.move_seconds),
        done_share=done if live else 1.0,
        calendar=hours,
        predecessors=links,
    )


def _progress(op: RoutingOperation) -> tuple[float, float]:
    """The pieces of the whole step, and the finished share of them."""
    if not isinstance(op, OrderOperation):
        raise TypeError("an order holds order operations")
    if not op.qty_to_produce:
        return 0.0, 0.0
    return op.qty_to_produce, 1.0 - op.qty_remaining / op.qty_to_produce


def _machine_time(op: RoutingOperation, quantity: float, shop: FlowShop) -> tuple[float, Hours]:
    """Setup and run seconds on the machine that counts for the step, and its hours."""
    options = {option.machine_id: option for option in processing_options(op, shop.index)}
    machines = [shop.index.machines[machine_id] for machine_id in options]
    own = [machine for machine in machines if machine.work_center_id == op.work_center_id]
    fastest = min(own or machines, key=lambda m: (-m.efficiency, m.id), default=None)
    if fastest is not None:
        option = options[fastest.id]
        return option.fixed_seconds + quantity * option.unit_seconds, shop.hours[fastest.id]
    # Only a finished step may have no active machine left. Its standard time still counts.
    standard = min(op.options, key=lambda o: o.preference, default=None)
    if standard is None:
        return 0.0, None
    fixed = standard.setup_seconds + standard.fixed_run_seconds
    return fixed + quantity * standard.run_seconds_per_unit, None
