"""The release gate in a plan: no unreleased order starts before its release date.

`release_gate` finds the dates and `hold_until` writes them into a request:

* the first plant steps of a gated order start at its release date or later. A vendor in front
  of a step starts with the order, so that step waits for the date plus the vendor's lead time;
* a rush order, and an order that has started, is never held. A finished or running step, a lock
  on a start and the frozen window all count as started;
* under the rope, `drum_starts` gives the planned drum steps of each order, and the date follows
  from them. An order without one follows its due date;
* an order that has no release date is planned without the gate, and `Gate` names it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace

from twinflow.erp._jobs import JobHead
from twinflow.erp._routes import vendor_lead
from twinflow.erp.build import FarDue
from twinflow.erp.flow_jobs import FlowOrder
from twinflow.erp.profile import ErpPolicy
from twinflow.scheduling import (
    BufferRatioMissing,
    BufferSettings,
    CompiledProblem,
    Job,
    KnownDelay,
    Schedule,
    SchedulingProfile,
    SolveRequest,
    drum_slots,
    rope_date,
)

__all__ = ["DrumStarts", "Gate", "drum_starts", "hold_until", "release_gate"]

DrumStarts = Mapping[str, Mapping[str, float]]
"""By order number, the start of each planned drum step under its `FlowStep` id."""


@dataclass(frozen=True)
class Gate:
    """The release dates after `as_of`, in seconds, and the orders that could not be gated."""

    dates: dict[str, float]
    without_ratio: tuple[str, ...]
    far: tuple[FarDue, ...]


def drum_starts(compiled: CompiledProblem, schedule: Schedule, drum: str) -> DrumStarts:
    """The drum's part of a plan, with split orders put together again.

    The parts of a split step count as one step that starts with the first part. UnknownDrum
    when the shop has no such center.
    """
    whole = {part: name for name, parts in compiled.split_map.items() for part in parts}

    def unsplit(name: str) -> str:
        while name in whole:
            name = whole[name]
        return name

    # The overrides and the frozen zone are already in the compiled problem.
    request = SolveRequest(
        schema_version="2.0", problem=compiled.problem, profile=SchedulingProfile()
    )
    found: dict[str, dict[str, float]] = {}
    for slot in drum_slots(request, schedule, drum):
        order = unsplit(slot.order)
        step = f"step:{unsplit(slot.step).removeprefix(f'{order}:')}"
        starts = found.setdefault(order, {})
        starts[step] = min(slot.start, starts.get(step, slot.start))
    return found


def release_gate(
    orders: Iterable[FlowOrder],
    settings: BufferSettings,
    free: Collection[str],
    starts: DrumStarts,
) -> Gate:
    """The gate of the unreleased `orders`. Those in `free` are never held.

    `starts` is empty without the rope: every date then follows from the due date.
    """
    dates: dict[str, float] = {}
    without_ratio: list[str] = []
    far: list[FarDue] = []
    for order in orders:
        number = order.job.job_id
        if order.head.held:
            continue
        if order.far is not None:
            far.append(order.far)
        slots = starts.get(number, {})
        undated = order.job.due is None or order.far is not None
        if number in free or _is_free(order.head) or (undated and not slots):
            continue
        try:
            date = rope_date(order.job, slots, settings, 0.0)
        except BufferRatioMissing:
            without_ratio.append(number)
            continue
        if date is not None and date > 0:
            dates[number] = date
    return Gate(dates=dates, without_ratio=tuple(without_ratio), far=tuple(far))


def hold_until(
    request: SolveRequest,
    delays: Iterable[KnownDelay],
    orders: Iterable[FlowOrder],
    dates: Mapping[str, float],
    policy: ErpPolicy,
) -> tuple[SolveRequest, tuple[KnownDelay, ...]]:
    """The request with every first step held until its date, and the delays that explain it."""
    heads = {order.job.job_id: order.head for order in orders if order.job.job_id in dates}
    jobs = tuple(
        _held(job, heads[job.id], dates[job.id], policy) if job.id in heads else job
        for job in request.problem.jobs
    )
    problem = request.problem.model_copy(update={"jobs": jobs})
    gates = [gate for number, head in heads.items() for gate in _gates(head, dates[number])]
    moved = [_after_gate(delay, dates.get(delay.job_id, 0.0)) for delay in delays]
    return request.model_copy(update={"problem": problem}), (*gates, *moved)


def _is_free(head: JobHead) -> bool:
    started = any(op.status in ("in_process", "complete") for op in head.order.operations)
    return head.order.rush or started


def _held(job: Job, head: JobHead, date: float, policy: ErpPolicy) -> Job:
    """The job whose steps that start with the order wait for `date`."""
    earliest = {
        f"{job.id}:{step.op.op_id}": date + vendor_lead(step.vendors, policy)
        for step in head.walk.steps
        if step.vendors or not step.links
    }
    operations = tuple(
        op.model_copy(update={"ready_time": max(op.ready_time, earliest.get(op.id, 0.0))})
        for op in job.operations
    )
    return job.model_copy(update={"operations": operations})


def _gates(head: JobHead, date: float) -> Iterator[KnownDelay]:
    """The release cause on every first step. A later date of the order itself covers it."""
    if date <= head.release_date:
        return
    for step in head.walk.steps:
        if not step.links:
            yield KnownDelay(
                job_id=head.order.id,
                operation_id=f"{head.order.id}:{step.op.op_id}",
                cause="release",
                record=head.order.id,
                until=date,
            )


def _after_gate(delay: KnownDelay, date: float) -> KnownDelay:
    """A vendor that starts with the order starts at its release date."""
    with_order = delay.from_operation_id is None and delay.operation_id is not None
    if delay.cause != "vendor" or not with_order:
        return delay
    return replace(delay, after=delay.after + date, until=delay.until + date)
