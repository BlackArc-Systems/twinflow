"""Latest finish: each job as late as its due date, its next step and the machines allow.

Registers `latest_finish` (family `construction`, deterministic). Three passes, all on the
dispatch kernel:

1. **Fixed steps.** A running step stays at `now`, and a step pinned to a start (a lock or
   the frozen zone) stays in its window.
2. **Backward.** The non-delay dispatch engine runs the free steps of every job with a due
   date on the shop with time reversed: links and calendars turned round, a job's due date is
   when its last step comes free, and the fixed steps are blocks. Before the first interval
   of a calendar the time counts as open, so work that is long overdue still gets a place.
3. **Forward.** A job with a step that would start before `now`, its release, its machine is
   free, or a fixed step before it is done, is taken out whole. So is every job that waits on
   such a job. Those jobs, and the ones without a due date, are placed one after another in
   rule order (first the jobs with work ahead of a pinned step): each step on the machine
   where it ends first, in the first gap that holds it. `Schedule.moved_forward` names the
   ones with a due date.

The rule is read once per step and machine, as of `now`, with every step waiting. The backward
pass takes the lowest priority first, so the finished sequence reads in rule order. Equal
priorities go by step id (`id_order`), also read from the back.

A step with no work is planned backward as `_INSTANT` long, so that it starts while its machine
is open and not at the moment it closes.

Params: `rule` (a priority rule by registry name, default `edd`) and `id_order` (`text` or
`number`). Setups that depend on the sequence, batches, restarts, transfer lots, unattended
runs and longest waits have no reversed form here: `solve()` refuses them by name.
A calendar does not say how far it was drawn up, so a due date after its last interval is
planned from that interval; whoever builds the calendar refuses such a date.
"""

from __future__ import annotations

import heapq
import math
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar

from twinflow.scheduling import registry
from twinflow.scheduling.calendar_math import next_working
from twinflow.scheduling.kernel.decode import Decoded
from twinflow.scheduling.kernel.dispatch import (
    Dispatched,
    DispatchEngine,
    DispatchState,
    PriorityRule,
    dispatched_schedule,
)
from twinflow.scheduling.kernel.id_order import IdOrder, id_key, id_order_param
from twinflow.scheduling.kernel.index import (
    Calendar,
    Link,
    MachineData,
    OpData,
    PinWindow,
    ProblemIndex,
)
from twinflow.scheduling.model import MovedForward, ObjectiveSpec, Problem, Schedule, ScheduleIssue
from twinflow.scheduling.registry import SolverSpec
from twinflow.scheduling.seam import Feature, ParamValue, SolveContext

NAME = "latest_finish"
DEFAULT_RULE = "edd"
CAPABILITIES = frozenset(
    {
        Feature.ALTERNATIVES,
        Feature.CALENDARS,
        Feature.PAUSE,
        Feature.OPERATORS,
        Feature.LAGS,
        Feature.IN_PROGRESS,
        Feature.MACHINE_STATE,
        Feature.PINS,
    }
)
_SLACK = 1e-9
"""Float slack when two times are compared; far below the verifier's 1e-6."""
_INSTANT = 1.0
_DEADLINE_STRIDE = 64
"""Placements between deadline checks."""

Key = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class _Span:
    """Where a step runs: machine position, start and end."""

    machine: int
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class _TooSoon:
    """A pinned step (position) was placed before the work ahead of it was done."""

    step: int
    not_before: float


Spans = Mapping[int, _Span]
"""Spans by op position."""


def _issue(code: str, path: str, message: str) -> ScheduleIssue:
    return ScheduleIssue(code=code, path=path, message=message)


# --- the rule, read once ---------------------------------------------------------------------


class _RuleOrder:
    """The rule's keys as of `now`: the smallest key runs first, ties by step id."""

    def __init__(self, index: ProblemIndex, rule: PriorityRule, id_order: IdOrder) -> None:
        # Without links every step is ready, so the rule can read any of them.
        unlinked = index.with_ops([replace(op, predecessors=()) for op in index.ops])
        self._rule = rule
        self._state = DispatchEngine(unlinked, rule).initial_state()
        by_id = sorted(index.op_ids, key=lambda op_id: id_key(op_id, id_order))
        self._rank = {op_id: float(rank) for rank, op_id in enumerate(by_id)}
        self._keys: dict[tuple[str, str], Key] = {}

    def key(self, op_id: str, machine_id: str) -> Key:
        found = self._keys.get((op_id, machine_id))
        if found is None:
            state = self._state
            last = state.last_op(machine_id)
            value = self._rule.index(state, op_id, machine_id, state.index.now, last)
            priority = value if isinstance(value, tuple) else (value,)
            found = (*(-v for v in priority), self._rank[op_id])
            self._keys[op_id, machine_id] = found
        return found


@dataclass(frozen=True, slots=True)
class _FromTheBack:
    """The rule of the backward pass: the step that runs last in rule order goes first."""

    order: _RuleOrder

    def index(
        self, state: DispatchState, op_id: str, machine_id: str, t: float, last_op_id: str | None
    ) -> Key:
        return self.order.key(op_id, machine_id)


# --- the planner -----------------------------------------------------------------------------


class _Planner:
    """One solve: the three passes of the module docstring."""

    def __init__(self, index: ProblemIndex, order: _RuleOrder, deadline: float) -> None:
        self._index = index
        self._order = order
        self._deadline = deadline
        self._fixed: Spans = {}
        self._running_until: dict[int, float] = {}
        """When the running step of a machine (position) is done."""
        self._not_before: dict[int, float] = {}
        """Per pinned step, when the work ahead of it was done in an earlier attempt."""

    def run(self) -> tuple[Dispatched, tuple[MovedForward, ...]] | ScheduleIssue:
        """Plan; again while a pinned step has to move up in its window for work before it."""
        while True:
            result = self._attempt()
            if not isinstance(result, _TooSoon):
                return result
            if result.not_before > _latest_start(self._index.ops[result.step]) + _SLACK:
                op_id = self._index.op_ids[result.step]
                message = f"{op_id}: the work before it is not done at its fixed start"
                return _issue("no_feasible_slot", op_id, message)
            self._not_before[result.step] = result.not_before

    def _attempt(self) -> tuple[Dispatched, tuple[MovedForward, ...]] | ScheduleIssue | _TooSoon:
        fixed = self._place_fixed()
        if isinstance(fixed, ScheduleIssue):
            return fixed
        self._fixed = fixed
        self._running_until = {
            span.machine: span.end
            for p, span in fixed.items()
            if self._index.ops[p].in_progress is not None
        }
        late = self._place_backward()
        if isinstance(late, ScheduleIssue):
            return late
        early = {self._index.ops[p].job_pos for p, span in late.items() if self._too_early(p, span)}
        no_due = {j for j, job in enumerate(self._index.jobs) if job.due is None}
        forward = self._with_followers(early | no_due)
        placed = self._place_forward(late, forward)
        while isinstance(placed, ScheduleIssue):
            # A kept step can lose its place to a fixed step without work: its job moves too.
            p = self._index.pos.get(placed.path)
            if p is None or p in fixed or self._index.ops[p].job_pos in forward:
                return placed
            forward = self._with_followers(forward | {self._index.ops[p].job_pos})
            placed = self._place_forward(late, forward)
        broken = self._broken_rule(placed)
        return broken or (self._dispatched(placed), self._moved(late, forward))

    # --- pass 1: fixed steps ---------------------------------------------------------------

    def _place_fixed(self) -> Spans | ScheduleIssue:
        """Spans of the running and pinned steps; free steps are not waited for."""
        index = self._index
        fixed = {p for p, op in enumerate(index.ops) if _is_fixed(op)}
        # The step that must start first goes first, so a wide window never takes the place of
        # a locked step. At the same start, a step without work goes in front of the longer one.
        keys = {
            p: (_latest_start(index.ops[p]), index.ops[p].options[0].run, float(p))
            for p in fixed
            if index.ops[p].in_progress is None
        }
        ops = [
            replace(
                op,
                release=max(op.release, self._not_before.get(p, -math.inf)),
                predecessors=_links_to(op, fixed),
            )
            if p in fixed
            else op
            for p, op in enumerate(index.ops)
        ]
        return self._fill(ops, keys)

    # --- pass 2: backward --------------------------------------------------------------------

    def _place_backward(self) -> Spans | ScheduleIssue:
        """The latest span of each free step of a job with a due date, past or not."""
        index = self._index
        waits_for: dict[int, list[tuple[int, Link]]] = {}
        for q, op in enumerate(index.ops):
            for link in op.predecessors:
                waits_for.setdefault(link.pred_pos, []).append((q, link))
        ops: list[OpData] = []
        for p, op in enumerate(index.ops):
            due = index.jobs[op.job_pos].due
            span = self._fixed.get(p)
            if span is None and due is not None:
                ops.append(self._reversed_op(op, due, waits_for.get(p, [])))
            elif span is not None and op.in_progress is None:
                ops.append(_block(op, span, index))
        mirror = replace(
            index.with_ops(ops),
            now=-math.inf,
            horizon_end=None,
            machines=tuple(
                replace(m, available_from=-math.inf, calendar=_reversed_calendar(m.calendar))
                for m in index.machines
            ),
            pools={
                pool_id: replace(pool, calendar=_reversed_calendar(pool.calendar))
                for pool_id, pool in index.pools.items()
            },
        )
        engine = DispatchEngine(mirror, _FromTheBack(self._order))
        state = engine.initial_state()
        for p, span in self._fixed.items():
            state.hold_crew(index.ops[p].operator_needs, -span.end, -span.start)
        issue = engine.dispatch(state, self._deadline)
        if issue is not None:
            return issue
        spans = {index.pos[mirror.op_ids[p]]: span for p, span in _spans(state).items()}
        return {
            p: _Span(s.machine, -s.end, -s.start) for p, s in spans.items() if p not in self._fixed
        }

    def _reversed_op(self, op: OpData, due: float, waiting: Sequence[tuple[int, Link]]) -> OpData:
        """`op` in reversed time: free when it is due or when a fixed step after it starts."""
        latest = due if self._index.horizon_end is None else min(due, self._index.horizon_end)
        links = []
        for q, link in waiting:
            if q in self._fixed:
                latest = min(latest, self._fixed[q].start - link.min_lag)
            else:
                links.append(Link(self._index.op_ids[q], q, link.min_lag, None, None))
        return replace(
            op,
            release=-latest,
            predecessors=tuple(links),
            options=tuple(replace(o, run=o.run or _INSTANT) for o in op.options),
            pin=None,
            # Past this the step would start too early, so a less preferred machine is better.
            local_due=-_earliest(self._index, op),
        )

    # --- which jobs go forward ----------------------------------------------------------------

    def _too_early(self, p: int, span: _Span) -> bool:
        """Whether the step cannot start there: see pass 3 in the module docstring."""
        index = self._index
        op, machine = index.ops[p], index.machines[span.machine]
        limits = [_earliest(index, op), machine.available_from, _reach(index, op, machine)]
        limits.append(self._running_until.get(span.machine, -math.inf))
        limits += [
            self._fixed[link.pred_pos].end + link.min_lag
            for link in op.predecessors
            if link.pred_pos in self._fixed
        ]
        return span.start < max(limits) - _SLACK

    def _with_followers(self, jobs: Collection[int]) -> set[int]:
        """`jobs` (positions) and every job with a free step that waits on one of them."""
        index = self._index
        found = set(jobs)
        waiting = [p for j in found for p in index.jobs[j].ops]
        while waiting:
            p = waiting.pop()
            if p in self._fixed:
                continue
            for q in index.successors[p]:
                job = index.ops[q].job_pos
                if q not in self._fixed and job not in found:
                    found.add(job)
                    waiting.extend(index.jobs[job].ops)
        return found

    def _moved(self, late: Spans, forward: set[int]) -> tuple[MovedForward, ...]:
        """The forward jobs that have a due date, with the start it asked for."""
        index = self._index
        moved = []
        for j, job in enumerate(index.jobs):
            spans = {p: late[p] for p in job.ops if p in late}
            if j not in forward or not spans:
                continue
            known = all(
                s.start >= _reach(index, index.ops[p], index.machines[s.machine]) - _SLACK
                for p, s in spans.items()
            )
            needed = min(s.start for s in spans.values()) if known else None
            moved.append(MovedForward(job_id=job.id, needed_start=needed))
        return tuple(moved)

    # --- pass 3: forward ----------------------------------------------------------------------

    def _place_forward(self, late: Spans, forward: set[int]) -> Spans | ScheduleIssue:
        """Every step: the fixed and kept ones where they are, then the `forward` jobs."""
        index = self._index
        kept = {p: s for p, s in late.items() if index.ops[p].job_pos not in forward}
        pinned = {**self._fixed, **kept}
        ranks = self._job_ranks(forward)
        ops: list[OpData] = []
        keys: dict[int, Key] = {}
        for p, op in enumerate(index.ops):
            span = pinned.get(p)
            if op.in_progress is not None:
                ops.append(op)
            elif span is None:
                ops.append(op)
                keys[p] = (1.0, ranks[op.job_pos], float(op.route_pos))
            else:
                ops.append(_pinned(op, span, index, _links_to(op, pinned)))
                keys[p] = (0.0, span.start, span.end)
        return self._fill(ops, keys)

    def _job_ranks(self, jobs: Collection[int]) -> dict[int, float]:
        """Place of each job in rule order, read from the steps it can begin with.

        Jobs with a pinned step that waits for their free work go first, the earliest pin first.
        """
        index = self._index
        pinned_at: dict[int, float] = {}
        for p in self._fixed:
            for link in index.ops[p].predecessors:
                if link.pred_pos not in self._fixed:
                    job = index.ops[link.pred_pos].job_pos
                    latest = _latest_start(index.ops[p])
                    pinned_at[job] = min(latest, pinned_at.get(job, math.inf))

        def key(j: int) -> Key:
            free = [p for p in index.jobs[j].ops if p not in self._fixed]
            first = [p for p in free if not _links_to(index.ops[p], free)]
            by_rule: Key = min(
                (
                    self._order.key(index.op_ids[p], option.machine_id)
                    for p in first
                    for option in index.ops[p].options
                ),
                default=(),
            )
            return (pinned_at.get(j, math.inf), *by_rule)

        return {j: float(rank) for rank, j in enumerate(sorted(jobs, key=key))}

    def _fill(self, ops: Sequence[OpData], keys: Mapping[int, Key]) -> Spans | ScheduleIssue:
        """Place the steps in `keys`, smallest key of the ready ones first, in the first gap.

        Returns the spans of those and of the running steps.
        """
        index = self._index.with_ops(ops)
        state = DispatchEngine(index, _FromTheBack(self._order)).initial_state()
        if state.issue is not None:
            return state.issue
        queue = [(keys[p], p) for p in keys if _is_ready(state, p)]
        heapq.heapify(queue)
        placed = 0
        while queue:
            if placed % _DEADLINE_STRIDE == 0 and time.monotonic() > self._deadline:
                return _issue("time_limit", "budget_seconds", f"{NAME} ran out of time")
            _, p = heapq.heappop(queue)
            issue = state.place(p, _first_to_end(state, p), gap_insertion=True)
            if issue is not None:
                return issue
            placed += 1
            for q in index.successors[p]:
                if q in keys and _is_ready(state, q):
                    heapq.heappush(queue, (keys[q], q))
        return _spans(state)

    # --- the answer ---------------------------------------------------------------------------

    def _broken_rule(self, spans: Spans) -> ScheduleIssue | _TooSoon | None:
        """A pinned step that starts before the work ahead of it is done, or work too late."""
        index = self._index
        for p, op in enumerate(index.ops):
            ready = max(
                (spans[k.pred_pos].end + k.min_lag for k in op.predecessors), default=-math.inf
            )
            if ready > spans[p].start + _SLACK:
                return _TooSoon(p, ready)
            if index.horizon_end is not None and spans[p].end > index.horizon_end + _SLACK:
                message = (
                    f"{op.id}: ends at {spans[p].end:g}, after horizon_end {index.horizon_end:g}"
                )
                return _issue("horizon_exceeded", op.id, message)
        return None

    def _dispatched(self, spans: Spans) -> Dispatched:
        """The spans as they are: a decode would pull every step to its earliest start."""
        index = self._index
        choice = {op.id: index.machines[spans[p].machine].id for p, op in enumerate(index.ops)}
        by_start = sorted(spans, key=lambda p: (spans[p].start, spans[p].end, index.op_ids[p]))
        starts = tuple(spans[p].start for p in range(len(index.ops)))
        decoded = Decoded(
            index=index,
            options=tuple(
                next(o for o in op.options if o.machine_id == choice[op.id]) for op in index.ops
            ),
            starts=starts,
            setup_ends=starts,
            ends=tuple(spans[p].end for p in range(len(index.ops))),
            batch_ids=(None,) * len(index.ops),
        )
        sequences = {
            machine.id: tuple(index.op_ids[p] for p in by_start if spans[p].machine == m)
            for m, machine in enumerate(index.machines)
        }
        return Dispatched(choice=choice, sequences=sequences, decoded=decoded)


# --- steps and machines ------------------------------------------------------------------------


def _is_fixed(op: OpData) -> bool:
    """Whether the step runs now or is pinned to a start (a lock or the frozen zone)."""
    return op.in_progress is not None or (op.pin is not None and op.pin.latest_start is not None)


def _latest_start(op: OpData) -> float:
    """The latest start the pin allows; -inf for a step that is not pinned to a start."""
    latest = op.pin.latest_start if op.pin else None
    return -math.inf if latest is None else latest


def _earliest(index: ProblemIndex, op: OpData) -> float:
    """The latest of `now`, the step's release and its pin's earliest start."""
    pinned = op.pin.earliest_start if op.pin else None
    return max(index.now, op.release, index.now if pinned is None else pinned)


def _links_to(op: OpData, positions: Collection[int]) -> tuple[Link, ...]:
    return tuple(link for link in op.predecessors if link.pred_pos in positions)


def _pinned(op: OpData, span: _Span, index: ProblemIndex, links: tuple[Link, ...]) -> OpData:
    """`op` held at `span`, waiting on `links` only."""
    machine_id = index.machines[span.machine].id
    return replace(
        op,
        options=tuple(o for o in op.options if o.machine_id == machine_id),
        pin=PinWindow(machine_id, span.start, span.start),
        predecessors=links,
    )


def _block(op: OpData, span: _Span, index: ProblemIndex) -> OpData:
    """A fixed step in reversed time: its machine is taken for exactly that long.

    A step without work at an opening is held at the closing before it: nothing may cross it.
    Its crew is not asked for here: `hold_crew` takes it before anything is placed.
    """
    run = span.end - span.start
    calendar = _reversed_calendar(index.machines[span.machine].calendar)
    start = -span.end if run else next_working(calendar, -span.end)
    if start is None:
        raise AssertionError(f"{op.id}: reversed time has no end")
    held = _pinned(op, _Span(span.machine, start, start + run), index, ())
    return replace(
        held,
        options=(replace(held.options[0], run=run),),
        release=-math.inf,
        local_due=None,
        operator_needs=(),
        shift_crossing="finish_unattended",
    )


def _first_opening(calendar: Calendar) -> float:
    if calendar is None:
        return -math.inf
    return calendar[0][0] if calendar else math.inf


def _reach(index: ProblemIndex, op: OpData, machine: MachineData) -> float:
    """How far back the calendars of the machine and of the step's crews are known."""
    crews = (index.pools[need.pool_id].calendar for need in op.operator_needs)
    return max(map(_first_opening, (machine.calendar, *crews)))


def _reversed_calendar(calendar: Calendar) -> Calendar:
    """The calendar in reversed time, always open before its first opening."""
    if calendar is None:
        return None
    opened = tuple((-end, -start) for start, end in reversed(calendar))
    return (*opened, (-_first_opening(calendar), math.inf))


def _spans(state: DispatchState) -> dict[int, _Span]:
    """The span of each step placed so far."""
    found = ((p, state.placement(p)) for p in range(len(state.index.ops)))
    # There are no setups, so a step starts when its setup ends.
    return {p: _Span(at[0], at[1].setup_end, at[1].end) for p, at in found if at is not None}


def _is_ready(state: DispatchState, p: int) -> bool:
    index = state.index
    return p in state.candidates(index.machine_pos[index.ops[p].options[0].machine_id])


def _first_to_end(state: DispatchState, p: int) -> int:
    """The machine where `p` ends first in a gap (ties: preference cost, then machine id).

    The first option when no machine has a slot: placing there names the issue.
    """
    index = state.index
    best: tuple[float, float, str] | None = None
    for option in index.ops[p].options:
        end = state.trial_end(p, index.machine_pos[option.machine_id], gap_insertion=True)
        if end is not None:
            key = (end, option.preference_cost, option.machine_id)
            best = key if best is None else min(best, key)
    return index.machine_pos[best[2] if best else index.ops[p].options[0].machine_id]


# --- the solver ----------------------------------------------------------------------------------


def _rule_from_params(params: Mapping[str, ParamValue]) -> PriorityRule | ScheduleIssue:
    path = f"profile.method_params.{NAME}"
    unknown = sorted(set(params) - {"rule", "id_order"})
    if unknown:
        return _issue("invalid_method_param", path, f"unknown param {unknown[0]}")
    chosen = params.get("rule", DEFAULT_RULE)
    if not isinstance(chosen, str):
        return _issue("invalid_method_param", f"{path}.rule", "rule must be a rule name")
    try:
        return registry.rule(chosen)
    except registry.UnknownRuleError as error:
        return _issue("invalid_method_param", f"{path}.rule", str(error))


class LatestFinishSolver:
    """`latest_finish` behind the `Solver` seam: FEASIBLE, or UNKNOWN with one named issue."""

    enforces_budget: ClassVar[bool] = True
    accepts_id_order: ClassVar[bool] = True

    @property
    def name(self) -> str:
        return NAME

    @property
    def capabilities(self) -> frozenset[Feature]:
        return CAPABILITIES

    def solve(
        self,
        problem: Problem,
        *,
        objective: ObjectiveSpec,
        budget_seconds: float,
        context: SolveContext,
    ) -> Schedule:
        """One plan, cut off with `time_limit` at `context.deadline`."""
        started = time.perf_counter()
        index = ProblemIndex.build(problem)
        rule = _rule_from_params(context.params)
        if isinstance(rule, ScheduleIssue):
            return dispatched_schedule(NAME, rule, index, objective, context, started)
        try:
            id_order = id_order_param(context.params)
        except ValueError as error:
            path = f"profile.method_params.{NAME}"
            issue = _issue("invalid_method_param", path, str(error))
            return dispatched_schedule(NAME, issue, index, objective, context, started)
        order = _RuleOrder(index, rule, id_order)
        result = _Planner(index, order, context.deadline).run()
        if isinstance(result, ScheduleIssue):
            return dispatched_schedule(NAME, result, index, objective, context, started)
        plan, moved = result
        schedule = dispatched_schedule(NAME, plan, index, objective, context, started)
        return schedule.model_copy(update={"moved_forward": moved})


SOLVERS = (
    SolverSpec(
        name=NAME,
        family="construction",
        factory=LatestFinishSolver,
        deterministic=True,
        capabilities=CAPABILITIES,
    ),
)
"""Registry entry (D-069)."""
