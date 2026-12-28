"""Operation rules of the problem builder (COMP-116 steps 4 to 7).

Shared by production-order jobs and rush jobs, so both follow one set of rules:

* options (step 4): a machine-level ERP option gives one `ProcessingOption`; a
  work-center-level option gives one per ACTIVE machine of that center; times divide by the
  machine's efficiency; the ERP setup is added to `fixed_seconds` unless the MACHINE's own
  work center has a profile setup function (D-124; that is the function TF-002 applies);
  `preference_cost = preference * penalty`. An ERP option on a substitute center sets
  `ProcessingOption.work_center_id` to that center (None when it is the op's center). When
  two ERP options reach one machine the cheapest wins, so option order never matters. With
  `use_alternates = false` only the lowest-`preference` options count (all of them on a
  tie), plus the machine an in-process op already runs on;
* precedence (step 5, D-123): `_routes.walk_route`. The caller picks the vendor of each outside
  op first (`swap_vendors`);
* whole seconds: with `whole_seconds` the fixed plus run time of an option is a whole number;
* status (step 6): an in-process op runs on its machine (or an inferred free one, see
  `_jobs.running_machines`) for `qty_remaining * unit_seconds`, with no operator needs (its
  crew is already committed);
* shift crossing and crews (TF-005 ruling): a batch op (one with a `BatchSpec`) takes
  `batch_shift_crossing`, every other op `shift_crossing_default`; a `finish_unattended`
  op holds its crew for the setup phase only, any other op for setup and run;
* batch lots (orchestrator ruling, SDD deviation): a batch op whose lot exceeds its
  `BatchSpec.capacity` gets no `batch_family`, so it runs alone for its full time.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from twinflow.erp._checks import best_preference, machine_in_use
from twinflow.erp._routes import RouteStep
from twinflow.erp.profile import ErpPolicy, ShiftCrossing
from twinflow.erp.schema import (
    ErpSnapshot,
    Machine,
    OperationOption,
    OrderOperation,
    OutsideProcess,
    RoutingOperation,
)
from twinflow.scheduling import round_up_seconds
from twinflow.scheduling.model import (
    Operation,
    OperationStatus,
    OperatorNeed,
    Precedence,
    ProcessingOption,
)

__all__ = [
    "ShopIndex",
    "build_shop_index",
    "lot_fits_batch",
    "make_operation",
    "preferred_machines",
    "processing_options",
    "swap_vendors",
]


@dataclass(frozen=True)
class ShopIndex:
    """Machine lookups and the option policy, built once per build."""

    machines: dict[str, Machine]
    active_by_center: dict[str, tuple[Machine, ...]]
    penalty: float
    setup_centers: frozenset[str]
    use_alternates: bool


def build_shop_index(snapshot: ErpSnapshot, policy: ErpPolicy) -> ShopIndex:
    """Index machines by id (first wins) and active machines per center (sorted by id)."""
    machines: dict[str, Machine] = {}
    active: defaultdict[str, list[Machine]] = defaultdict(list)
    for machine in sorted(snapshot.machines, key=lambda m: m.id):
        machines.setdefault(machine.id, machine)
        if machine.active:
            active[machine.work_center_id].append(machine)
    return ShopIndex(
        machines=machines,
        active_by_center={center: tuple(found) for center, found in active.items()},
        penalty=policy.alternate_penalty_seconds,
        setup_centers=frozenset(policy.setup_functions),
        use_alternates=policy.use_alternates,
    )


def processing_options(op: RoutingOperation, shop: ShopIndex) -> tuple[ProcessingOption, ...]:
    """Expand the op's ERP options onto active machines, one option per machine, by id."""
    best: dict[str, ProcessingOption] = {}
    for option, machines in _allowed(op, op.options, shop):
        substitute = None if option.work_center_id == op.work_center_id else option.work_center_id
        for machine in machines:
            with_setup = machine.work_center_id not in shop.setup_centers
            candidate = _processing_option(option, machine, with_setup, shop.penalty, substitute)
            current = best.get(machine.id)
            if current is None or _cost(candidate) < _cost(current):
                best[machine.id] = candidate
    return tuple(best[machine_id] for machine_id in sorted(best))


def preferred_machines(op: RoutingOperation, shop: ShopIndex) -> tuple[str, ...]:
    """The op's active option machines, most preferred first (a center option: by id)."""
    ranked = sorted(op.options, key=lambda o: (o.preference, o.machine_id or "", o.work_center_id))
    found: dict[str, None] = {}
    for _option, machines in _allowed(op, ranked, shop):
        found.update(dict.fromkeys(machine.id for machine in machines))
    return tuple(found)


def swap_vendors(
    operations: Iterable[RoutingOperation], policy: ErpPolicy
) -> tuple[RoutingOperation, ...]:
    """The ops with each outside op at the vendor `vendor_swap` picks (work out already stays)."""
    if policy.vendor_swap == "never":
        return tuple(operations)
    return tuple(
        op
        if op.outside is None or (isinstance(op, OrderOperation) and op.status == "in_process")
        else op.model_copy(update={"outside": _fastest_vendor(op.outside, op.outside_alternates)})
        for op in operations
    )


def _fastest_vendor(
    original: OutsideProcess, alternates: tuple[OutsideProcess, ...]
) -> OutsideProcess:
    """The shortest lead; a tie keeps the original vendor, then the smallest vendor id."""
    best = min(alternates, key=lambda o: (o.lead_seconds, o.vendor_id), default=original)
    return best if best.lead_seconds < original.lead_seconds else original


def make_operation(
    job_id: str,
    step: RouteStep,
    options: tuple[ProcessingOption, ...],
    *,
    quantity: float,
    batch_default: str,
    ready_time: float,
    status: OperationStatus,
    policy: ErpPolicy,
) -> Operation:
    """Assemble the TF-002 operation `job_id:op_id` for one route step."""
    op = step.op
    family = _setup_family(op, policy)
    if policy.whole_seconds:
        options = tuple(_whole_option(option, quantity) for option in options)
    crossing = policy.shift_crossing_default if op.batch is None else policy.batch_shift_crossing
    return Operation(
        id=f"{job_id}:{op.op_id}",
        work_center_id=op.work_center_id,
        quantity=quantity,
        options=options,
        predecessors=tuple(
            Precedence(operation_id=f"{job_id}:{link.op_id}", min_lag=link.lag)
            for link in step.links
        ),
        ready_time=ready_time,
        setup_params=dict(op.setup_params),
        setup_family=family,
        batch_family=(family or batch_default) if lot_fits_batch(op, quantity) else None,
        operator_needs=_operator_needs(op, crossing, status),
        shift_crossing=crossing,
        status=status,
    )


def _whole_option(option: ProcessingOption, quantity: float) -> ProcessingOption:
    """The option with `fixed + quantity * unit` rounded up to a whole second.

    The rounding goes into the fixed time, so a split lot still takes its share of the run.
    """
    unit = option.unit_seconds
    total = round_up_seconds(option.fixed_seconds + quantity * unit)
    if quantity * unit > total:  # float dust over a whole number
        unit = total / quantity
        while quantity * unit > total:
            unit = math.nextafter(unit, 0.0)
    fixed = total - quantity * unit
    return option.model_copy(update={"fixed_seconds": fixed, "unit_seconds": unit})


def _operator_needs(
    op: RoutingOperation, crossing: ShiftCrossing, status: OperationStatus
) -> tuple[OperatorNeed, ...]:
    """The op's crew; none while running, the setup phase only when it finishes unattended."""
    if op.crew is None or status.state == "in_progress":
        return ()
    return (
        OperatorNeed(
            pool_id=op.crew.labor_pool_id,
            quantity=op.crew.size,
            phase="setup" if crossing == "finish_unattended" else "both",
        ),
    )


def lot_fits_batch(op: RoutingOperation, quantity: float) -> bool:
    """A batch op is batched only when its lot fits the capacity; a bigger lot runs alone."""
    return op.batch is not None and quantity <= op.batch.capacity


def _allowed(
    op: RoutingOperation, options: Iterable[OperationOption], shop: ShopIndex
) -> Iterator[tuple[OperationOption, tuple[Machine, ...]]]:
    """Each option with the active machines the policy lets the op use, in `options` order."""
    best = best_preference(op)
    current = machine_in_use(op)
    for option in options:
        machines = _targets(option, shop)
        if shop.use_alternates or option.preference == best:
            yield option, machines
        else:
            yield option, tuple(machine for machine in machines if machine.id == current)


def _targets(option: OperationOption, shop: ShopIndex) -> tuple[Machine, ...]:
    """Active machines an ERP option can run on (unknown or inactive: none)."""
    if option.machine_id is None:
        return shop.active_by_center.get(option.work_center_id, ())
    machine = shop.machines.get(option.machine_id)
    return (machine,) if machine is not None and machine.active else ()


def _processing_option(
    option: OperationOption,
    machine: Machine,
    with_setup: bool,
    penalty: float,
    substitute: str | None,
) -> ProcessingOption:
    setup = option.setup_seconds if with_setup else 0.0
    return ProcessingOption(
        machine_id=machine.id,
        fixed_seconds=(option.fixed_run_seconds + setup) / machine.efficiency,
        unit_seconds=option.run_seconds_per_unit / machine.efficiency,
        preference_cost=option.preference * penalty,
        work_center_id=substitute,
    )


def _cost(option: ProcessingOption) -> tuple[float, float, float]:
    return (option.preference_cost, option.fixed_seconds, option.unit_seconds)


def _setup_family(op: RoutingOperation, policy: ErpPolicy) -> str | None:
    """The op's value of the profile's `setup_family_param`, as text."""
    if policy.setup_family_param is None:
        return None
    value = op.setup_params.get(policy.setup_family_param)
    return None if value is None else str(value)
