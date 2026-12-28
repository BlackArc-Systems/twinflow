"""Routes of the problem builder: which step follows which, and after how long (D-123).

A step follows the steps it names in `predecessors`, or without any the step before it by
sequence. Shared by the validator (`route_issues`) and the builder (`walk_route`):

* a finished or cancelled step holds nothing back: the step after it follows what came before
  it, with no time of its own;
* a vendor step is passed through too, plus its lead time;
* a link between two in-plant steps has `min_lag = wait + move` of the earlier step, plus the
  vendor lead between them, plus the `queue` of the later one (0 without `use_queue_time`).
  When several paths join the same two steps, the longest lag counts;
* vendor lead before every in-plant step shifts the release of the order. Vendor lead in front
  of some steps only is the earliest time of those steps;
* vendor lead after the last in-plant steps comes off the due date, the longest path of it.

With `whole_seconds` each of those times rounds up to a whole second on its own.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from twinflow.erp._checks import DONE_OPERATION_STATUSES, issue
from twinflow.erp.issues import ErpIssue
from twinflow.erp.profile import ErpPolicy
from twinflow.erp.schema import Lineage, OrderOperation, RoutingOperation
from twinflow.scheduling import round_up_seconds

__all__ = [
    "RouteLink",
    "RouteStep",
    "RouteWalk",
    "VendorPath",
    "is_live",
    "kept_predecessors",
    "live_predecessors",
    "route_issues",
    "seconds_under",
    "vendor_lead",
    "walk_route",
]

VendorPath = tuple[RoutingOperation, ...]
"""Vendor steps one after the other, with no in-plant step between them."""


@dataclass(frozen=True)
class RouteLink:
    """An earlier in-plant step, and the parts of the lag after it."""

    op_id: str
    handover: float
    """Wait and move time of the earlier step."""
    vendors: VendorPath
    lag: float
    """The handover, the vendors and the queue time of the later step."""


@dataclass(frozen=True)
class RouteStep:
    """One in-plant op with its links to earlier in-plant ops.

    `ready` is its own earliest time after `as_of`: the `vendors` in front of it that start with
    the order (unless they shift the whole release), and then its `queue`.
    """

    op: RoutingOperation
    queue: float
    ready: float
    vendors: VendorPath
    links: tuple[RouteLink, ...]


@dataclass(frozen=True)
class RouteWalk:
    """In-plant steps, each after its predecessors, plus the outside lead around them.

    `trailing_outside` is every vendor step after the last in-plant steps, `last_vendors` the
    longest path of them.
    """

    steps: tuple[RouteStep, ...]
    release_lead: float
    due_lead: float
    trailing_outside: tuple[RoutingOperation, ...]
    last_vendors: VendorPath


@dataclass(frozen=True)
class _Arrival:
    """The vendor steps between a step and the work before it, on the longest path of each."""

    after: dict[str, VendorPath]
    """By in-plant step before it."""
    from_start: VendorPath | None
    """From the release of the order; None when every path has an in-plant step."""


def is_live(op: RoutingOperation) -> bool:
    """Work still to do. A step of a standard routing always is."""
    return not (isinstance(op, OrderOperation) and op.status in DONE_OPERATION_STATUSES)


def seconds_under(policy: ErpPolicy, seconds: float) -> float:
    """A duration as the policy counts it: rounded up to a whole second, or as it is."""
    return round_up_seconds(seconds) if policy.whole_seconds else seconds


def route_issues(
    operations: Sequence[RoutingOperation], path: str, lineage: Lineage
) -> Iterator[ErpIssue]:
    """Predecessors that are not on the route (one per step), and one issue for a cycle."""
    known = {op.op_id for op in operations}
    for index, op in enumerate(operations):
        if not known.issuperset(op.predecessors or ()):
            yield issue("unknown_predecessor", f"{path}.operations[{index}]", op.lineage)
    try:
        _in_order(_predecessors(operations))
    except CycleError:
        yield issue("predecessor_cycle", path, lineage)


def live_predecessors(operations: Iterable[RoutingOperation]) -> dict[str, tuple[str, ...]]:
    """The live steps right before each live step, in-plant or at a vendor, by op id."""
    return kept_predecessors(operations, is_live)


def kept_predecessors(
    operations: Iterable[RoutingOperation], keep: Callable[[RoutingOperation], bool]
) -> dict[str, tuple[str, ...]]:
    """The kept steps right before each kept step; one left out passes on what it followed."""
    by_id = {op.op_id: op for op in operations}
    before = _predecessors(by_id.values())
    found: dict[str, tuple[str, ...]] = {}
    for op_id in _in_order(before):
        ids = (
            kept
            for previous in before[op_id]
            for kept in ((previous,) if keep(by_id[previous]) else found[previous])
        )
        found[op_id] = tuple(dict.fromkeys(ids))
    return {op_id: ids for op_id, ids in found.items() if keep(by_id[op_id])}


def vendor_lead(vendors: VendorPath, policy: ErpPolicy) -> float:
    """Clock seconds of vendor steps one after the other."""
    leads = (op.outside.lead_seconds for op in vendors if op.outside is not None)
    return sum((seconds_under(policy, lead) for lead in leads), 0.0)


def walk_route(operations: Iterable[RoutingOperation], policy: ErpPolicy) -> RouteWalk:
    """Link the live in-plant ops of a route that `route_issues` found nothing wrong with."""
    by_id = {op.op_id: op for op in operations}
    before = live_predecessors(by_id.values())
    order = _in_order(before)

    def longest(paths: Iterable[VendorPath]) -> VendorPath:
        return max(paths, key=lambda path: vendor_lead(path, policy), default=())

    arrivals: dict[str, _Arrival] = {}
    for op_id in order:
        paths: dict[str, list[VendorPath]] = {}
        starts: list[VendorPath] = [] if before[op_id] else [()]
        for previous in before[op_id]:
            op, arrival = by_id[previous], arrivals[previous]
            if op.outside is None:
                paths.setdefault(previous, []).append(())
                continue
            for plant_step, path in arrival.after.items():
                paths.setdefault(plant_step, []).append((*path, op))
            if arrival.from_start is not None:
                starts.append((*arrival.from_start, op))
        arrivals[op_id] = _Arrival(
            after={plant_step: longest(found) for plant_step, found in paths.items()},
            from_start=longest(starts) if starts else None,
        )
    plant = [op_id for op_id in order if by_id[op_id].outside is None]
    first = [arrivals[op_id].from_start or () for op_id in plant if not arrivals[op_id].after]
    release_lead = min((vendor_lead(path, policy) for path in first), default=0.0)
    trailing = _trailing(order, before, plant)
    ends: dict[str, VendorPath] = {}
    for op_id in trailing:
        earlier = longest(ends.get(previous, ()) for previous in before[op_id])
        ends[op_id] = (*earlier, by_id[op_id])
    last_vendors = longest(ends.values())
    return RouteWalk(
        steps=tuple(_step(by_id, op_id, arrivals[op_id], release_lead, policy) for op_id in plant),
        release_lead=release_lead,
        due_lead=vendor_lead(last_vendors, policy),
        trailing_outside=tuple(by_id[op_id] for op_id in trailing),
        last_vendors=last_vendors,
    )


def _step(
    by_id: Mapping[str, RoutingOperation],
    op_id: str,
    arrival: _Arrival,
    release_lead: float,
    policy: ErpPolicy,
) -> RouteStep:
    op = by_id[op_id]
    queue = seconds_under(policy, op.queue_seconds) if policy.use_queue_time else 0.0
    vendors = arrival.from_start or ()
    lead = vendor_lead(vendors, policy)
    if lead > release_lead:
        ready = lead + queue
    else:
        ready = 0.0 if arrival.after else queue
    links = []
    for previous, path in arrival.after.items():
        earlier = by_id[previous]
        wait = seconds_under(policy, earlier.wait_seconds)
        handover = wait + seconds_under(policy, earlier.move_seconds)
        lag = handover + queue + vendor_lead(path, policy)
        links.append(RouteLink(op_id=previous, handover=handover, vendors=path, lag=lag))
    return RouteStep(op=op, queue=queue, ready=ready, vendors=vendors, links=tuple(links))


def _trailing(
    order: Sequence[str], before: Mapping[str, tuple[str, ...]], plant: Collection[str]
) -> list[str]:
    """The vendor steps that no in-plant step comes after, in route order."""
    needed = set(plant)
    for op_id in reversed(order):
        if op_id in needed:
            needed.update(before[op_id])
    return [op_id for op_id in order if op_id not in needed]


def _predecessors(operations: Iterable[RoutingOperation]) -> dict[str, tuple[str, ...]]:
    """Each step's predecessors on the route, finished ones too; unknown ids are left out."""
    ordered = sorted(operations, key=lambda op: (op.sequence, op.op_id))
    known = {op.op_id for op in ordered}
    found: dict[str, tuple[str, ...]] = {}
    previous: tuple[str, ...] = ()
    for op in ordered:
        named = previous if op.predecessors is None else op.predecessors
        found[op.op_id] = tuple(op_id for op_id in named if op_id in known)
        previous = (op.op_id,)
    return found


def _in_order(before: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Step ids with every predecessor first; raises `CycleError`."""
    return list(TopologicalSorter(before).static_order())
