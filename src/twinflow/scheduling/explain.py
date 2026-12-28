"""Facts about a verified schedule: why a job is late, why one operation ran before another.

Pure functions on a compiled problem and a schedule that passed the verifier. They return
frozen records of ids and seconds, never prose and never a judgment: naming the rule that
chose an order is the caller's job.

**late_facts** walks back from the job's last operation, one `JobLink` per operation, along
the predecessor that was ready last. A link splits the time from `waiting_from` to `start`
into `Wait`s that touch and add up exactly. `waiting_from` is when the predecessor finished
(its transfer lot, with overlap), or `now` for an operation without an open predecessor.
Each known lower bound on the start takes the time from the bound before it up to itself. The
job's own bounds come first: a busy machine costs nothing while the job or its material is not
there, so it takes only the time after them.

- `predecessor`: the link's minimum lag (outside processing time sits there) and the
  transfer-lot rule;
- `release`: the later of the job's release and the operation's ready time;
- `machine_busy`: the operation just before it on the machine, or no operation when the
  machine itself was not available yet. The wait runs until that operation let go of the
  machine, so it includes the operations before it and any idle time between them;
- `pin`: the earliest start of a pin (a lock override or the frozen zone).

What is left is tested on calendars and crews, the rest of the plan staying where it is:

- `calendar_closed`: the first start the machine's calendar allows. An operation that does
  not fit in what is left of a shift waits for the next one, and that counts too;
- `operators`: the first start its operators allow, by their calendar and by what the rest
  of the plan uses;
- `unexplained`: anything after that. Waiting for a batch mate or for a later operation's
  maximum lag ends up here.

`cause` is the last wait's. With no wait it is `predecessor`, or `plan_start` for an operation
that starts at `now` or was already running. With a detached setup the bounds hold for the
end of the setup, so the start may come earlier by the setup's length.

**late_causes** names the record behind each wait of `late_facts`. The problem holds only sums:
a release is the latest of the release date, the material and the vendor time before the first
step, and a lag is move, vendor and queue time. The caller gives the parts as `KnownDelay`s.
What they leave of a lag is `queue`; what they leave of a release is `unexplained`. Without
delays (None, not recorded) both kinds of wait are `unexplained`, never a guess.

**late_jobs** lists the jobs that finish after their due date, without the chains.

**order_facts** describes two operations on one machine, the one that ran first first.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, TypeAlias

from twinflow.scheduling.calendar_math import (
    Intervals,
    finish_after_work,
    fits_within,
    next_working,
    work_seconds,
)
from twinflow.scheduling.kernel.index import OpData, OpOption, ProblemIndex
from twinflow.scheduling.model import Assignment, CompiledProblem, Schedule
from twinflow.scheduling.timeline import (
    PoolNeed,
    PoolTimeline,
    Slot,
    effective_calendar,
    hold_operators,
    operator_retry,
)

WaitCause: TypeAlias = Literal[
    "plan_start",
    "release",
    "predecessor",
    "machine_busy",
    "calendar_closed",
    "operators",
    "pin",
    "unexplained",
]

LateCauseName: TypeAlias = Literal[
    "job_ahead",
    "machine_not_free",
    "calendar",
    "material",
    "release",
    "vendor",
    "queue",
    "crew",
    "pin",
    "unexplained",
]

JOB_BOUNDS: frozenset[WaitCause] = frozenset({"predecessor", "release"})
"""Bounds of the job itself: until them it could not start on any machine."""

TOLERANCE = 1e-6
"""Seconds below which two times are the same (the verifier's tolerance)."""


# --- records ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Wait:
    """Seconds one cause kept an operation from starting.

    `operation_id` is the predecessor or the operation that held the machine; `lag_seconds`
    the predecessor link's minimum lag; `pool_id` the operator pool that was short, None
    when only several pools together were.
    """

    cause: WaitCause
    seconds: float
    operation_id: str | None = None
    lag_seconds: float = 0.0
    pool_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class JobLink:
    """One operation of the chain: what set its start (`cause`) and what it waited for.

    `waiting_from` plus the seconds of `waits` is `start`. `predecessor_id` is the next link's
    operation, None at the end of the chain.
    """

    operation_id: str
    machine_id: str
    waiting_from: float
    start: float
    setup_end: float
    end: float
    cause: WaitCause
    predecessor_id: str | None
    waits: tuple[Wait, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class JobLateness:
    """A job that finishes `seconds_late` (above 0) after its due date."""

    job_id: str
    due: float
    completion: float
    seconds_late: float


@dataclass(frozen=True, slots=True, kw_only=True)
class LateFacts:
    """When a job finishes against its due date, and the chain back from its last operation.

    `seconds_late` is 0 when the job is on time or has no due date.
    """

    job_id: str
    due: float | None
    completion: float
    seconds_late: float
    chain: tuple[JobLink, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownDelay:
    """One part of a job's release or of a lag, with the record behind it.

    It covers `after` to `until`, in seconds from the end of `from_operation_id`, or from `now`
    when that is None. Only a vendor between two steps has one: the step before it on its path.
    `operation_id` is the step that waits, None for a vendor after the last step. Of two parts
    over the same time, the first one given takes it.
    """

    job_id: str
    operation_id: str | None
    cause: Literal["release", "material", "vendor", "queue"]
    record: str
    until: float
    after: float = 0.0
    from_operation_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LateCause:
    """Seconds one record kept a job waiting.

    `record` is a job, machine, center, pool, vendor or purchase order, by `cause`; None when
    there is none to name. `link` and `wait` are the facts it came from, None for a vendor
    after the last step.
    """

    cause: LateCauseName
    record: str | None
    seconds: float
    link: JobLink | None = None
    wait: Wait | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class OperationFacts:
    """One operation as `order_facts` compares it.

    `ready` is the earliest start its job allows: `now`, release, material, predecessors as
    planned, and its pin. `earliest_start` is the first instant from there on at which the
    machine is available and the operation fits its machine and crew calendars, with its
    planned setup; other operations on the machine and crew load are left out. Setup and run
    are working seconds.
    """

    operation_id: str
    job_id: str
    start: float
    ready: float
    earliest_start: float
    due: float | None
    weight: float
    setup_seconds: float
    run_seconds: float


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderFacts:
    """Two operations on one machine; `first` is the one that ran first.

    `second_ready_at_first_start` is true when the second could have started when the first
    did: its `earliest_start` is not after the first's start.
    """

    machine_id: str
    first: OperationFacts
    second: OperationFacts
    second_ready_at_first_start: bool


# --- public functions ----------------------------------------------------------------------------


def late_facts(problem: CompiledProblem, schedule: Schedule, job_id: str) -> LateFacts:
    """How late `job_id` is and what set each start on the way (module docstring).

    ValueError when the schedule holds no operation of the job.
    """
    plan = _Plan.build(problem, schedule)
    job_pos = plan.index.job_pos.get(job_id)
    if job_pos is None:
        raise ValueError(f"job {job_id!r} has no scheduled operation")
    job = plan.index.jobs[job_pos]
    ids = [plan.index.op_ids[p] for p in job.ops]
    last = max((plan.assignment(op_id) for op_id in ids), key=_finish_order)
    chain = [_link(plan, last.operation_id)]
    while chain[-1].predecessor_id is not None:
        chain.append(_link(plan, chain[-1].predecessor_id))
    return LateFacts(
        job_id=job_id,
        due=job.due,
        completion=last.end,
        seconds_late=_seconds_late(job.due, last.end),
        chain=tuple(chain),
    )


def late_causes(
    problem: CompiledProblem, facts: LateFacts, delays: Sequence[KnownDelay] | None
) -> tuple[LateCause, ...]:
    """The waits of `facts` by record, from the last step back (module docstring)."""
    index = ProblemIndex.build(problem.problem)
    own = [delay for delay in delays or () if delay.job_id == facts.job_id]
    causes = [
        LateCause(cause=delay.cause, record=delay.record, seconds=delay.until - delay.after)
        for delay in reversed(own)
        if delay.operation_id is None
    ]
    for link in facts.chain:
        reached = link.waiting_from
        for wait in link.waits:
            if delays is not None and wait.cause in ("release", "predecessor"):
                causes += _split_wait(index, link, wait, reached, own)
            else:
                causes.append(_plain_cause(index, link, wait))
            reached += wait.seconds
    return tuple(causes)


def late_jobs(problem: CompiledProblem, schedule: Schedule) -> tuple[JobLateness, ...]:
    """The jobs that finish after their due date, by job id; jobs without a due are left out.

    The times are those of `late_facts`. One pass over the schedule, no chains.
    """
    index = ProblemIndex.build(problem.problem)
    completion: dict[str, float] = {}
    for a in schedule.assignments:
        job_id = index.job_of(a.operation_id)
        completion[job_id] = max(completion.get(job_id, a.end), a.end)
    late: list[JobLateness] = []
    for job_id, end in sorted(completion.items()):
        due = index.due(job_id)
        seconds = _seconds_late(due, end)
        if due is not None and seconds > 0:
            late.append(JobLateness(job_id=job_id, due=due, completion=end, seconds_late=seconds))
    return tuple(late)


def _seconds_late(due: float | None, completion: float) -> float:
    return 0.0 if due is None else max(0.0, completion - due)


def order_facts(
    problem: CompiledProblem, schedule: Schedule, first_op: str, second_op: str
) -> OrderFacts:
    """The facts behind the order of two operations on one machine, given in either order.

    ValueError when they are the same operation, one is not scheduled, or they run on
    different machines.
    """
    if first_op == second_op:
        raise ValueError("order_facts needs two different operations")
    plan = _Plan.build(problem, schedule)
    first, second = sorted((plan.assignment(first_op), plan.assignment(second_op)), key=_run_order)
    if first.machine_id != second.machine_id:
        raise ValueError(f"{first_op!r} and {second_op!r} do not run on the same machine")
    facts = _operation_facts(plan, first), _operation_facts(plan, second)
    return OrderFacts(
        machine_id=first.machine_id,
        first=facts[0],
        second=facts[1],
        second_ready_at_first_start=facts[1].earliest_start <= first.start + TOLERANCE,
    )


# --- the plan ------------------------------------------------------------------------------------


def _run_order(a: Assignment) -> tuple[float, float, str]:
    """The verifier's machine sequence order."""
    return a.start, a.end, a.operation_id


def _finish_order(a: Assignment) -> tuple[float, float, str]:
    return a.end, a.start, a.operation_id


@dataclass(frozen=True, slots=True)
class _Plan:
    """The problem's index and the schedule by operation and by machine."""

    index: ProblemIndex
    by_op: dict[str, Assignment]
    sequences: dict[str, list[Assignment]] = field(default_factory=dict)

    @classmethod
    def build(cls, compiled: CompiledProblem, schedule: Schedule) -> _Plan:
        index = ProblemIndex.build(compiled.problem)
        plan = cls(index, {a.operation_id: a for a in schedule.assignments})
        for a in sorted(schedule.assignments, key=_run_order):
            plan.sequences.setdefault(a.machine_id, []).append(a)
        return plan

    def assignment(self, op_id: str) -> Assignment:
        if op_id not in self.by_op or op_id not in self.index.pos:
            raise ValueError(f"operation {op_id!r} is not scheduled")
        return self.by_op[op_id]

    def option(self, a: Assignment) -> OpOption:
        options = self.index.options(a.operation_id)
        return next(option for option in options if option.machine_id == a.machine_id)

    def before(self, a: Assignment) -> Assignment | None:
        """The operation just before `a` on its machine; batch mates are not before it."""
        sequence = self.sequences[a.machine_id]
        earlier = sequence[: sequence.index(a)]
        return next((b for b in reversed(earlier) if not _batch_mates(a, b)), None)

    def machine_free(self, a: Assignment) -> float:
        """When the machine was free for `a`: the end of the one before, or its own state."""
        before = self.before(a)
        if before is not None:
            return before.end
        machine = self.index.machines[self.index.machine_pos[a.machine_id]]
        return max(self.index.now, machine.available_from)


def _batch_mates(a: Assignment, b: Assignment) -> bool:
    return a.batch_id is not None and a.batch_id == b.batch_id


# --- lower bounds on a start ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Bound:
    """The earliest start one cause allows; `base` is when a predecessor (lot) finished."""

    cause: WaitCause
    earliest: float
    operation_id: str | None = None
    lag: float = 0.0
    base: float = -math.inf


def _gate_shift(op: OpData, a: Assignment) -> float:
    """How far before its material the start may be: the setup phase when it is detached."""
    return a.setup_end - a.start if op.setup_detached else 0.0


def _predecessor_bound(plan: _Plan, op: OpData, a: Assignment) -> _Bound | None:
    """The bound of the predecessor that was ready last; None without an open one."""
    bounds: list[_Bound] = []
    for link in op.predecessors:
        pred = plan.assignment(link.pred_id)
        base, end_floor = pred.end, -math.inf
        if link.overlap is not None:
            made = plan.option(pred)
            base = pred.setup_end + made.fixed_seconds + link.overlap * made.unit_seconds
            end_floor = pred.end + link.overlap * plan.option(a).unit_seconds
        gate = base + link.min_lag - _gate_shift(op, a)
        earliest = max(gate, end_floor - (a.end - a.start))
        bounds.append(_Bound("predecessor", earliest, link.pred_id, link.min_lag, base))
    return max(bounds, key=lambda b: (b.earliest, b.base, b.operation_id), default=None)


def _other_bounds(plan: _Plan, op: OpData, a: Assignment) -> list[_Bound]:
    """Release, machine and pin, in the order that decides a tie."""
    before = plan.before(a)
    holder = None if before is None else before.operation_id
    bounds = [
        _Bound("release", op.release - _gate_shift(op, a)),
        _Bound("machine_busy", plan.machine_free(a), holder),
    ]
    if op.pin is not None and op.pin.earliest_start is not None:
        bounds.append(_Bound("pin", op.pin.earliest_start))
    return bounds


# --- the first start calendars and crews allow --------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Fit:
    """Finds the first start of one assignment, keeping its machine and its planned setup."""

    op: OpData
    setup_seconds: float
    run_seconds: float

    @classmethod
    def of(cls, plan: _Plan, op: OpData, a: Assignment) -> _Fit:
        setup, run = _work(plan, op, a)
        return cls(op, setup, run)

    def first_start(
        self,
        earliest: float,
        calendar: Intervals,
        needs: Sequence[PoolNeed] = (),
        pools: dict[str, PoolTimeline] | None = None,
    ) -> float | None:
        """The first allowed start at or after `earliest`; None when the calendar runs out."""
        start = earliest
        while True:
            slot = self._slot(start, calendar)
            if slot is None:
                return None
            retry = operator_retry(slot, needs, pools or {})
            if retry is None:
                return slot.start
            if retry == math.inf:
                return None
            start = max(retry, math.nextafter(slot.start, math.inf))

    def _slot(self, earliest: float, calendar: Intervals) -> Slot | None:
        """The first slot the calendar allows, by the operation's `shift_crossing` rule."""
        total = self.setup_seconds + self.run_seconds
        start = next_working(calendar, earliest)
        if self.op.shift_crossing == "forbid":
            while start is not None and not fits_within(calendar, start, start + total, TOLERANCE):
                start = _next_opening(calendar, start)
        if start is None:
            return None
        setup_end: float | None = start + self.setup_seconds
        end: float | None = start + total
        if self.op.shift_crossing == "pause":
            setup_end = finish_after_work(calendar, start, self.setup_seconds, TOLERANCE)
            end = finish_after_work(calendar, start, total, TOLERANCE)
        if setup_end is None or end is None:
            return None
        return Slot(start=start, setup_end=setup_end, end=end, setup_seconds=self.setup_seconds)


def _next_opening(calendar: Intervals, t: float) -> float | None:
    """The start of the first working interval after `t`."""
    return next((start for start, _ in calendar or () if start > t), None)


def _calendars(plan: _Plan, op: OpData, a: Assignment) -> tuple[Intervals, Intervals]:
    """The machine's calendar, and that calendar while the whole crew is on shift."""
    machine = plan.index.machines[plan.index.machine_pos[a.machine_id]].calendar
    pools = (plan.index.pools[need.pool_id].calendar for need in op.operator_needs)
    return machine, effective_calendar(machine, pools)


def _work(plan: _Plan, op: OpData, a: Assignment) -> tuple[float, float]:
    """Setup and run seconds of an assignment, breaks left out."""
    if op.shift_crossing != "pause" or op.in_progress is not None:
        return a.setup_end - a.start, a.end - a.setup_end
    calendar = _calendars(plan, op, a)[1]
    setup = work_seconds(calendar, a.start, a.setup_end)
    return setup, work_seconds(calendar, a.setup_end, a.end)


def _crew_load(plan: _Plan, op: OpData, a: Assignment, since: float) -> dict[str, PoolTimeline]:
    """What the rest of the plan uses, from `since` to the end of `a`, of the pools it needs."""
    wanted = {need.pool_id for need in op.operator_needs}
    pools = {p: PoolTimeline(p, plan.index.pools[p].size) for p in wanted}
    for b in plan.by_op.values():
        if b.end <= since or b.start >= a.end or b is a or _batch_mates(a, b):
            continue
        if b.operation_id not in plan.index.pos:
            continue
        needs = [n for n in plan.index.op(b.operation_id).operator_needs if n.pool_id in wanted]
        slot = Slot(
            start=b.start, setup_end=b.setup_end, end=b.end, setup_seconds=b.setup_end - b.start
        )
        hold_operators(slot, needs, pools)
    return pools


# --- late facts -----------------------------------------------------------------------------------


def _link(plan: _Plan, op_id: str) -> JobLink:
    a, op = plan.assignment(op_id), plan.index.op(op_id)
    if op.in_progress is not None:
        return _job_link(a, a.start, "plan_start", None, ())
    bounds = _other_bounds(plan, op, a)
    pred = _predecessor_bound(plan, op, a)
    since = plan.index.now
    if pred is not None:
        since = min(max(since, min(pred.base, pred.earliest)), a.start)
        bounds.insert(0, pred)
    waits = _bound_waits(bounds, since, a.start)
    reached = since + math.fsum(wait.seconds for wait in waits)
    waits += _resource_waits(plan, op, a, reached)
    quiet: WaitCause = "plan_start" if pred is None else "predecessor"
    cause = waits[-1].cause if waits else quiet
    return _job_link(a, since, cause, None if pred is None else pred.operation_id, waits)


def _job_link(
    a: Assignment,
    since: float,
    cause: WaitCause,
    predecessor_id: str | None,
    waits: Sequence[Wait],
) -> JobLink:
    return JobLink(
        operation_id=a.operation_id,
        machine_id=a.machine_id,
        waiting_from=since,
        start=a.start,
        setup_end=a.setup_end,
        end=a.end,
        cause=cause,
        predecessor_id=predecessor_id,
        waits=tuple(waits),
    )


def _bound_waits(bounds: Sequence[_Bound], since: float, start: float) -> list[Wait]:
    """The time from `since` split over the bounds: first the job's own, then machine and pin.

    Each group goes in time order; ties go to the first listed.
    """
    waits: list[Wait] = []
    reached = since
    for bound in sorted(bounds, key=lambda b: (b.cause not in JOB_BOUNDS, b.earliest)):
        until = min(bound.earliest, start)
        if until <= reached + TOLERANCE:
            continue
        seconds = until - reached
        waits.append(
            Wait(
                cause=bound.cause,
                seconds=seconds,
                operation_id=bound.operation_id,
                lag_seconds=bound.lag,
            )
        )
        reached = until
    return waits


def _resource_waits(plan: _Plan, op: OpData, a: Assignment, reached: float) -> list[Wait]:
    """What is left up to the start: machine calendar, then operators, then unexplained."""
    if a.start <= reached + TOLERANCE:
        return []
    machine_calendar, crew_calendar = _calendars(plan, op, a)
    fit = _Fit.of(plan, op, a)
    opened = _until(fit.first_start(reached, machine_calendar), a.start)
    waits = _wait("calendar_closed", reached, opened)
    manned = opened
    if op.operator_needs and opened < a.start - TOLERANCE:
        pools = _crew_load(plan, op, a, opened)
        found = fit.first_start(opened, crew_calendar, op.operator_needs, pools)
        manned = _until(found, a.start)
        if manned > opened + TOLERANCE:
            pool_id = _short_pool(plan, fit, machine_calendar, pools, opened)
            waits += _wait("operators", opened, manned, pool_id)
    return waits + _wait("unexplained", manned, a.start)


def _until(found: float | None, start: float) -> float:
    """A first allowed start, never after the real one (float noise)."""
    return start if found is None else min(found, start)


def _wait(cause: WaitCause, since: float, until: float, pool_id: str | None = None) -> list[Wait]:
    if until <= since + TOLERANCE:
        return []
    return [Wait(cause=cause, seconds=until - since, pool_id=pool_id)]


def _short_pool(
    plan: _Plan,
    fit: _Fit,
    machine_calendar: Intervals,
    pools: dict[str, PoolTimeline],
    since: float,
) -> str | None:
    """The pool that alone delays the start most; None when no single pool delays it."""
    longest, short = since + TOLERANCE, None
    for pool_id in sorted(pools):
        needs = [need for need in fit.op.operator_needs if need.pool_id == pool_id]
        calendar = effective_calendar(machine_calendar, [plan.index.pools[pool_id].calendar])
        alone = fit.first_start(since, calendar, needs, pools)
        if alone is not None and alone > longest:
            longest, short = alone, pool_id
    return short


# --- late causes ----------------------------------------------------------------------------------


def _plain_cause(index: ProblemIndex, link: JobLink, wait: Wait) -> LateCause:
    """A wait as one cause; a release or a lag has several parts, so it is `unexplained` here."""
    cause: LateCauseName = "unexplained"
    record: str | None = None
    if wait.cause == "machine_busy" and wait.operation_id is not None:
        cause, record = "job_ahead", index.job_of(wait.operation_id)
    elif wait.cause == "machine_busy":
        cause, record = "machine_not_free", link.machine_id
    elif wait.cause == "calendar_closed":
        cause, record = "calendar", link.machine_id
    elif wait.cause == "operators":
        cause, record = "crew", wait.pool_id
    elif wait.cause == "pin":
        cause = "pin"
    return LateCause(cause=cause, record=record, seconds=wait.seconds, link=link, wait=wait)


def _split_wait(
    index: ProblemIndex, link: JobLink, wait: Wait, since: float, delays: Sequence[KnownDelay]
) -> list[LateCause]:
    """A release or predecessor wait over its known parts; the rest is one cause at the end."""
    between_steps = wait.cause == "predecessor"
    whole = _plain_cause(index, link, wait)
    if between_steps:
        whole = replace(whole, cause="queue", record=index.work_center(link.operation_id))
    origin = link.waiting_from if between_steps else index.now
    causes: list[LateCause] = []
    reached, end = since, since + wait.seconds
    for part in _parts_of(link, wait, delays):
        start, until = max(reached, origin + part.after), min(end, origin + part.until)
        if until > start + TOLERANCE:
            seconds = until - start
            causes.append(replace(whole, cause=part.cause, record=part.record, seconds=seconds))
            reached = until
    rest = wait.seconds - math.fsum(cause.seconds for cause in causes)
    if rest > TOLERANCE:
        causes.append(replace(whole, seconds=rest))
    return causes


def _parts_of(link: JobLink, wait: Wait, delays: Sequence[KnownDelay]) -> list[KnownDelay]:
    """The parts of a lag count from the step before it, the parts of a release from `now`."""
    came_from = wait.operation_id if wait.cause == "predecessor" else None
    return [
        delay
        for delay in delays
        if delay.operation_id == link.operation_id and delay.from_operation_id == came_from
    ]


# --- order facts ----------------------------------------------------------------------------------


def _operation_facts(plan: _Plan, a: Assignment) -> OperationFacts:
    op = plan.index.op(a.operation_id)
    job = plan.index.jobs[op.job_pos]
    setup, run = _work(plan, op, a)
    ready = earliest = a.start
    if op.in_progress is None:
        pred = _predecessor_bound(plan, op, a)
        bounds = [b for b in _other_bounds(plan, op, a) if b.cause != "machine_busy"]
        if pred is not None:
            bounds.append(pred)
        ready = min(max(plan.index.now, *(b.earliest for b in bounds)), a.start)
        machine = plan.index.machines[plan.index.machine_pos[a.machine_id]]
        calendar = _calendars(plan, op, a)[1]
        fit = _Fit(op, setup, run)
        earliest = _until(fit.first_start(max(ready, machine.available_from), calendar), a.start)
    return OperationFacts(
        operation_id=a.operation_id,
        job_id=job.id,
        start=a.start,
        ready=ready,
        earliest_start=earliest,
        due=job.due,
        weight=job.weight,
        setup_seconds=setup,
        run_seconds=run,
    )
