"""Problem builder: ERP snapshot + planning profile -> TF-002 `SolveRequest` (COMP-116).

`build_problem_from_erp(snapshot, profile) -> BuildResult` (D-111, D-114):

1. `validate_snapshot`; any hard issue blocks: no request, no problem digest.
2. Open orders become jobs (`_jobs.py`), their in-plant ops become operations
   (`_operations.py`); material readiness (COMP-115, D-122) runs in job priority order.
3. Active machines, work centers, calendars with priced overtime (COMP-114, COMP-126,
   D-125; `_machine_calendars.py`), operator pools and the profile's setup functions
   complete the problem; every collection is sorted by id. Calendars run to the expansion
   cap past the planning window; `Problem.horizon_end` is set only with `hard_horizon`
   (ruling A, DEV-12). In-process ops whose crew is off shift are paused, each with a hard
   lock onto its machine in the request's overrides (ruling B, `_paused.py`).
4. Problem id = `"erp-" + sha256("\\n".join([snapshot digest, profile digest,
   BUILDER_VERSION]))[:16]`; problem digest = SHA-256 of the request's canonical JSON. The
   request is round-tripped through TF-002 `parse_request`; a failure is a builder bug and
   becomes a hard `builder_invariant` issue (never an exception).

Issues from the validator, material readiness and the builder are merged in that order. A
later source's issue is dropped when an earlier source already reported the same code for the
same lineage (or path, when there is no lineage); the result is sorted by (severity with
hard first, path, code).

`build_rush_job(snapshot, profile, rush)` applies the same job rules to an item's standard
routing (REQ-163). Pure and deterministic: no clock read.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Hashable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from twinflow.erp._checks import DONE_OPERATION_STATUSES, issue, no_active_option
from twinflow.erp._delays import known_delays
from twinflow.erp._jobs import JobHead, build_job, job_heads, jobs_order, running_machines
from twinflow.erp._machine_calendars import machine_calendars
from twinflow.erp._operations import (
    ShopIndex,
    build_shop_index,
    make_operation,
    processing_options,
    swap_vendors,
)
from twinflow.erp._paused import off_shift_pools, paused_locks
from twinflow.erp._routes import route_issues, walk_route
from twinflow.erp.calendars import (
    calendar_limit_days,
    expansion_seconds,
    horizon_days_for,
    horizon_seconds,
)
from twinflow.erp.issues import ErpIssue
from twinflow.erp.materials import material_ready_times
from twinflow.erp.profile import ErpPolicy, PlanningProfile, profile_digest
from twinflow.erp.schema import ErpSnapshot, Lineage, Routing, RoutingOperation
from twinflow.erp.validate import validate_snapshot
from twinflow.scheduling import KnownDelay, parse_request
from twinflow.scheduling.model import (
    BatchCapacity,
    Id,
    Job,
    Machine,
    MachineState,
    OperationStatus,
    OperatorPool,
    PosFloat,
    Problem,
    SetupFunction,
    SolveRequest,
    WorkCenter,
)

__all__ = [
    "BUILDER_VERSION",
    "BuildResult",
    "FarDue",
    "RushOrder",
    "VendorSwap",
    "build_problem_from_erp",
    "build_rush_job",
    "due_after_calendar",
    "far_due",
    "find_routing",
    "rush_vendor_swaps",
]

BUILDER_VERSION = "erp-build-1"
REQUEST_SCHEMA_VERSION: Literal["2.0"] = "2.0"

_SEVERITY_RANK = {"hard": 0, "soft": 1}


@dataclass(frozen=True)
class FarDue:
    """An order due after the calendars end.

    `horizon_days` is the setting that reaches the date, None when it is past `limit_days`.
    """

    order: str
    day: dt.date
    horizon_days: int | None
    limit_days: int


class VendorSwap(BaseModel):
    """An outside operation planned at a faster vendor than the one the ERP names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation_id: str
    from_vendor_id: str
    to_vendor_id: str
    from_lead_seconds: float
    to_lead_seconds: float


class BuildResult(BaseModel):
    """The outcome of one build: a ready request, or the hard issues that block it.

    `horizon_seconds` is the planning window length (`profile.erp.horizon_days` real days),
    in both horizon modes; plans flag jobs that end past it (ruling A). `vendor_swaps` names
    every outside op that `vendor_swap = "when_faster"` moved to another vendor. `delays` are the
    parts of each release, ready time and lag, with the record behind each (`_delays.py`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ready", "blocked"]
    issues: tuple[ErpIssue, ...]
    request: SolveRequest | None
    problem_digest: str | None
    snapshot_digest: str
    profile_digest: str
    builder_version: str = BUILDER_VERSION
    counts: dict[str, int]
    lineage_index: dict[str, Lineage]
    horizon_seconds: float
    vendor_swaps: tuple[VendorSwap, ...] = ()
    delays: tuple[KnownDelay, ...] = ()


class RushOrder(BaseModel):
    """A new order to insert into a plan; built from the item's standard routing."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    order_id: Id
    item_id: Id
    quantity: PosFloat
    due: AwareDatetime
    customer_id: Id | None = None
    routing_id: Id | None = None
    bom_id: Id | None = None
    material_site_id: Id | None = None


def build_problem_from_erp(snapshot: ErpSnapshot, profile: PlanningProfile) -> BuildResult:
    """Build the TF-002 request for every open order of `snapshot` under `profile`."""
    report = validate_snapshot(snapshot, profile)
    digests = (report.snapshot_digest, profile_digest(profile))
    window = horizon_seconds(profile.erp.horizon_days)
    if report.hard_count:
        return _blocked(digests, report.issues, window)
    try:
        return _build(snapshot, profile, digests, report.issues)
    except ValidationError:
        found = issue("builder_invariant", "$", None)
        return _blocked(digests, _merge(report.issues, (found,)), window)


def build_rush_job(
    snapshot: ErpSnapshot, profile: PlanningProfile, rush: RushOrder
) -> Job | tuple[ErpIssue, ...]:
    """The rush order as a TF-002 job, or the issue that prevents it, such as `no_routing`.

    `routing_id` picks a routing of the item; without it the item's smallest routing id wins.
    The job takes the rush class, `release` 0 and `due` = real seconds from `as_of`.
    """
    routing = find_routing(snapshot, rush.item_id, rush.routing_id)
    if routing is None:
        return (issue("no_routing", "$.routings", None),)
    if len({op.op_id for op in routing.operations}) < len(routing.operations):
        return (issue("duplicate_key", "$.routings", routing.lineage),)
    broken = tuple(route_issues(routing.operations, "$.routings", routing.lineage))
    if broken:
        return broken
    shop = build_shop_index(snapshot, profile.erp)
    walk = walk_route(swap_vendors(routing.operations, profile.erp), profile.erp)
    if not walk.steps:
        return (issue("no_in_plant_rush_operation", "$.routings", routing.lineage),)
    operations = []
    for step in walk.steps:
        options = processing_options(step.op, shop)
        if not options:
            alternates = profile.erp.use_alternates
            return (no_active_option("$.routings", step.op.lineage, alternates),)
        operations.append(
            make_operation(
                rush.order_id,
                step,
                options,
                quantity=rush.quantity,
                batch_default=rush.item_id,
                ready_time=step.ready,
                status=OperationStatus(),
                policy=profile.erp,
            )
        )
    # Timestamps, not datetime subtraction: two datetimes sharing one tzinfo subtract as
    # wall clock, which is wrong across a DST change.
    due = rush.due.timestamp() - snapshot.as_of.timestamp() - walk.due_lead
    return Job(
        id=rush.order_id,
        weight_class=profile.erp.rush_class,
        release=walk.release_lead,
        due=due,
        operations=tuple(operations),
    )


def due_after_calendar(
    snapshot: ErpSnapshot, policy: ErpPolicy, problem: Problem
) -> tuple[FarDue, ...]:
    """Open orders due after the calendars end.

    "As late as possible" has no answer for them, so a caller refuses to plan them backward.
    """
    open_jobs = {job.id for job in problem.jobs if job.status == "open"}
    heads = (head for head in job_heads(snapshot, policy) if head.order.id in open_jobs)
    return tuple(far for head in heads if (far := far_due(head, policy)) is not None)


def far_due(head: JobHead, policy: ErpPolicy) -> FarDue | None:
    """The due date of an order when it is after the calendars end; None when it is not."""
    if head.due is None or head.due_day is None or head.due <= expansion_seconds(policy):
        return None
    return FarDue(
        order=head.order.id,
        day=head.due_day,
        horizon_days=horizon_days_for(head.due, policy),
        limit_days=calendar_limit_days(policy),
    )


def rush_vendor_swaps(
    snapshot: ErpSnapshot, profile: PlanningProfile, rush: RushOrder
) -> tuple[VendorSwap, ...]:
    """The vendor swaps inside the job `build_rush_job` gives for the same arguments."""
    routing = find_routing(snapshot, rush.item_id, rush.routing_id)
    if routing is None:
        return ()
    return tuple(_vendor_swaps(rush.order_id, routing.operations, profile.erp))


# --- build steps -------------------------------------------------------------------------------


def _build(
    snapshot: ErpSnapshot,
    profile: PlanningProfile,
    digests: tuple[str, str],
    validator_issues: tuple[ErpIssue, ...],
) -> BuildResult:
    """Steps 2 to 11 on a snapshot the validator passed."""
    policy = profile.erp
    shop = build_shop_index(snapshot, policy)
    heads = job_heads(snapshot, policy)
    plan = material_ready_times(snapshot, jobs_order(heads, policy), policy)
    running = running_machines(heads, shop, off_shift_pools(snapshot))
    jobs: list[Job] = []
    builder_issues: list[ErpIssue] = []
    for head in heads:
        job, op_issues = build_job(head, plan, shop, policy, running)
        jobs.append(job)
        builder_issues.extend((*head.issues, *op_issues))
    problem = _problem(snapshot, profile, digests, jobs, heads, shop)
    request = SolveRequest(
        schema_version=REQUEST_SCHEMA_VERSION,
        problem=problem,
        profile=profile.scheduling,
        overrides=paused_locks(running.paused, running.machines),
    )
    issues = _merge(validator_issues, plan.issues, builder_issues)
    window = horizon_seconds(policy.horizon_days)
    dumped = request.model_dump(mode="json")
    if parse_request(dumped) != request:
        invariant = issue("builder_invariant", "$", None)
        return _blocked(digests, _merge(issues, (invariant,)), window)
    return BuildResult(
        status="ready",
        issues=issues,
        request=request,
        problem_digest=_sha256_json(dumped),
        snapshot_digest=digests[0],
        profile_digest=digests[1],
        counts=_counts(problem, heads),
        lineage_index=_lineage_index(heads),
        horizon_seconds=window,
        vendor_swaps=tuple(
            swap
            for head in heads
            for swap in _vendor_swaps(
                head.order.id,
                [op for op in head.order.operations if op.status not in DONE_OPERATION_STATUSES],
                policy,
            )
        ),
        delays=known_delays(heads, plan, policy),
    )


def _vendor_swaps(
    job_id: str, operations: Sequence[RoutingOperation], policy: ErpPolicy
) -> Iterator[VendorSwap]:
    """One record per op of the job that `swap_vendors` sends to another vendor."""
    for before, after in zip(operations, swap_vendors(operations, policy), strict=True):
        if before.outside is None or after.outside is None or before.outside == after.outside:
            continue
        yield VendorSwap(
            operation_id=f"{job_id}:{before.op_id}",
            from_vendor_id=before.outside.vendor_id,
            to_vendor_id=after.outside.vendor_id,
            from_lead_seconds=before.outside.lead_seconds,
            to_lead_seconds=after.outside.lead_seconds,
        )


def _problem(
    snapshot: ErpSnapshot,
    profile: PlanningProfile,
    digests: tuple[str, str],
    jobs: list[Job],
    heads: list[JobHead],
    shop: ShopIndex,
) -> Problem:
    """Assemble the TF-002 problem; every collection sorted by id."""
    machine_ids_to_calendar, calendars = machine_calendars(snapshot, profile)
    machines = _machines(shop, machine_ids_to_calendar, jobs, heads)
    policy = profile.erp
    functions = {function.id: function for function in policy.setup_functions.values()}
    if policy.whole_seconds:
        functions = {
            key: function.model_copy(update={"whole_seconds": True})
            for key, function in functions.items()
        }
    return Problem(
        id=_problem_id(digests),
        now=0.0,
        horizon_end=horizon_seconds(policy.horizon_days) if policy.hard_horizon else None,
        jobs=tuple(sorted(jobs, key=lambda job: job.id)),
        machines=machines,
        work_centers=_work_centers(snapshot, profile.erp.setup_functions),
        calendars=calendars,
        operator_pools=tuple(
            OperatorPool(id=pool.id, size=pool.size, calendar_id=pool.calendar_id)
            for pool in sorted(snapshot.labor_pools, key=lambda pool: pool.id)
        ),
        setup_functions=tuple(functions[key] for key in sorted(functions)),
    )


def _machines(
    shop: ShopIndex,
    machine_calendars: dict[str, str | None],
    jobs: Iterable[Job],
    heads: Iterable[JobHead],
) -> tuple[Machine, ...]:
    """Active machines with calendar, batch capacity and the end of their running op."""
    busy_until: dict[str, float] = {}
    for job in jobs:
        for op in job.operations:
            status = op.status
            if status.machine_id is not None and status.remaining_seconds is not None:
                end = max(busy_until.get(status.machine_id, 0.0), status.remaining_seconds)
                busy_until[status.machine_id] = end
    batches: dict[str, BatchCapacity] = {}
    for head in heads:
        for step in head.walk.steps:
            if step.op.batch is not None:
                spec = step.op.batch
                capacity = BatchCapacity(capacity=spec.capacity, unit=spec.unit)
                batches.setdefault(step.op.work_center_id, capacity)
    return tuple(
        Machine(
            id=machine.id,
            work_center_id=machine.work_center_id,
            calendar_id=machine_calendars[machine.id],
            batch=batches.get(machine.work_center_id),
            state=MachineState(available_from=busy_until.get(machine.id, 0.0)),
        )
        for machine in sorted(shop.machines.values(), key=lambda m: m.id)
        if machine.active
    )


def _work_centers(
    snapshot: ErpSnapshot, setup_functions: dict[str, SetupFunction]
) -> tuple[WorkCenter, ...]:
    ids = sorted({wc.id for wc in snapshot.work_centers})
    return tuple(
        WorkCenter(
            id=wc_id,
            setup_function_id=setup_functions[wc_id].id if wc_id in setup_functions else None,
        )
        for wc_id in ids
    )


def find_routing(snapshot: ErpSnapshot, item: str | None, routing_id: str | None) -> Routing | None:
    """The named routing when it belongs to the item, else the item's smallest routing id.

    Without an item the routing's name is enough.
    """
    routings = sorted(
        (routing for routing in snapshot.routings if item is None or routing.item_id == item),
        key=lambda routing: routing.id,
    )
    if routing_id is None:
        return routings[0] if routings else None
    return next((routing for routing in routings if routing.id == routing_id), None)


# --- envelope ----------------------------------------------------------------------------------


def _problem_id(digests: tuple[str, str]) -> str:
    joined = "\n".join([*digests, BUILDER_VERSION])
    return "erp-" + hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def _sha256_json(value: Any) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _counts(problem: Problem, heads: Iterable[JobHead]) -> dict[str, int]:
    done = ("complete", "cancelled")
    return {
        "jobs": len(problem.jobs),
        "operations": sum(len(job.operations) for job in problem.jobs),
        "machines": len(problem.machines),
        "held_jobs": sum(1 for job in problem.jobs if job.status == "held"),
        "done_operations": sum(
            1 for head in heads for op in head.order.operations if op.status in done
        ),
    }


def _lineage_index(heads: Iterable[JobHead]) -> dict[str, Lineage]:
    """Lineage of every job (its order) and every operation (its order operation)."""
    index: dict[str, Lineage] = {}
    for head in heads:
        index[head.order.id] = head.order.lineage
        for step in head.walk.steps:
            index[f"{head.order.id}:{step.op.op_id}"] = step.op.lineage
    return dict(sorted(index.items()))


def _blocked(digests: tuple[str, str], issues: tuple[ErpIssue, ...], window: float) -> BuildResult:
    return BuildResult(
        status="blocked",
        issues=issues,
        request=None,
        problem_digest=None,
        snapshot_digest=digests[0],
        profile_digest=digests[1],
        counts=dict.fromkeys(("jobs", "operations", "machines", "held_jobs", "done_operations"), 0),
        lineage_index={},
        horizon_seconds=window,
    )


def _merge(*sources: Iterable[ErpIssue]) -> tuple[ErpIssue, ...]:
    """Concatenate sources; drop a later source's repeat of an earlier source's issue."""
    kept: list[ErpIssue] = []
    seen: set[Hashable] = set()
    for source in sources:
        found = list(source)
        kept.extend(found_issue for found_issue in found if _dedupe_key(found_issue) not in seen)
        seen.update(_dedupe_key(found_issue) for found_issue in found)
    return tuple(sorted(kept, key=_sort_key))


def _dedupe_key(found: ErpIssue) -> Hashable:
    return (found.code, found.lineage if found.lineage is not None else found.path)


def _sort_key(found: ErpIssue) -> tuple[int, str, str]:
    return (_SEVERITY_RANK[found.severity], found.path, found.code)
