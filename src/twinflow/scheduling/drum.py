"""Drum first: schedule one declared center, hold it, then plan everything else.

`solve_with_drum` works in two steps on the compiled request (overrides and frozen zone
already applied):

1. The drum problem: only the operations of the declared center, on that center's machines,
   with the rest of the route as time around them. An operation's head is the earliest its
   material can arrive when every other machine is free. Its tail is the time from its end to
   the end of each job it feeds, as an operation on a machine of its own, so every objective
   and due date keeps its meaning. Two drum operations on one route keep the time between them
   as a lag. These are estimates, without setups, from the fastest option of each other
   operation. A head walks the real calendars of machines and crews, because its start is
   known. The start of a lag or a tail is not: a lag is the working time alone, and a tail is
   stretched by the closed time of its machine's calendar. So a head or a lag is never longer
   than the real time, and the drum does not stand idle for it or lose a frozen start to it. A
   transfer lot between other operations counts as the whole lot in a lag or a tail.
2. The whole problem with each drum operation on its machine, behind the one before it there.
   The order is held and not the times: the drum step does not know when jobs that share an
   earlier machine really arrive, and a held start would leave the gap open. The rest of the
   route may still push the drum later. A pin of the request keeps its own window. When no plan
   keeps the order, for example with maximum lags, each drum operation is held at its earliest
   start instead, and the issue `drum_starts_held` says so.

An operation already running or pinned to a machine belongs to the drum exactly when that
machine is one of the center's. The plans are verified and measured on the original request.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from twinflow.scheduling.kernel.index import Calendar, OpData, OpOption, ProblemIndex
from twinflow.scheduling.kernel.stats import KLookup
from twinflow.scheduling.model import (
    MAX_MACHINES,
    MAX_TEXT_LENGTH,
    Assignment,
    Candidate,
    FrozenZone,
    Machine,
    Operation,
    Pin,
    PortfolioResult,
    Precedence,
    PreviousPlan,
    Problem,
    ProcessingOption,
    ScheduleIssue,
    SchedulingProfile,
    SolveRequest,
    WorkCenter,
)
from twinflow.scheduling.objectives import rank
from twinflow.scheduling.portfolio.pareto import menu
from twinflow.scheduling.portfolio.runner import MIN_STAGE_SECONDS, solve_portfolio
from twinflow.scheduling.solver import Prepared, check_solved, prepare
from twinflow.scheduling.timeline import (
    Gate,
    Placed,
    SlotRequest,
    effective_calendar,
    first_slot,
    material_gate,
)

DRUM_SHARE = 0.3
"""Share of the budget the drum step may use."""
DECIMALS = 6
"""Heads, lags and tails are rounded to microseconds, the finest time CP-SAT accepts."""
TAIL_PREFIX = "drum-tail"


def solve_with_drum(
    request: SolveRequest,
    center_id: str,
    *,
    drum_pipelines: Sequence[str],
    rest_pipelines: Sequence[str],
    budget_seconds: float | None = None,
    drum_share: float = DRUM_SHARE,
    seed: int = 0,
    k_lookup: KLookup | None = None,
) -> PortfolioResult:
    """Schedule `center_id` with `drum_pipelines`, then all work with `rest_pipelines`.

    The result is the second step's portfolio, checked on `request`. Without a drum schedule
    there is no second step: the result has no candidates and names why (`unknown_drum_center`,
    `drum_share`, a refusal of the request, or `drum_not_scheduled` after the solvers' own
    issues). An issue of one drum pipeline is reported even when another one succeeded; its
    path starts with `drum.`. `drum_pipeline` names the drum pipeline whose schedule was used.
    A center without open work leaves only the second step.
    """
    started = time.monotonic()
    budget = request.profile.time_budget_seconds if budget_seconds is None else budget_seconds
    prepared = prepare(request, budget)
    if prepared.compiled is None or prepared.issues:
        return _refused(request, prepared.issues, started)
    problem = prepared.compiled.problem
    issue = _argument_issue(problem, center_id, drum_share)
    if issue is not None:
        return _refused(request, (issue,), started)

    def rest(held: Problem) -> PortfolioResult:
        return solve_portfolio(
            _step_request(request, held, None),
            budget_seconds=max(budget - (time.monotonic() - started), MIN_STAGE_SECONDS),
            seed=seed,
            pipelines=rest_pipelines,
            k_lookup=k_lookup,
        )

    drum = _Drum.of(problem, center_id)
    issues: tuple[ScheduleIssue, ...] = ()
    drum_pipeline: str | None = None
    if drum.op_ids:
        drum_problem = _drum_problem(problem, drum)
        if len(drum_problem.machines) > MAX_MACHINES:
            message = f"the drum step needs more than {MAX_MACHINES} machines"
            return _refused(request, (_issue("drum_too_large", "center_id", message),), started)
        first = solve_portfolio(
            _step_request(request, drum_problem, drum.op_ids),
            budget_seconds=budget * drum_share,
            seed=seed,
            pipelines=drum_pipelines,
            k_lookup=k_lookup,
        )
        issues = _drum_issues(first)
        chosen = next((c for c in first.candidates if c.id == first.recommended), None)
        if chosen is None:
            message = f"no drum pipeline scheduled center {center_id}"
            failed = _issue("drum_not_scheduled", "drum", message)
            return _refused(request, (*issues, failed), started)
        drum_pipeline = "->".join(chosen.pipeline) or chosen.schedule.solver
        placed = {a.operation_id: a for a in chosen.schedule.assignments}
        result = rest(_held(problem, drum, placed))
        if result.recommended is None:
            second = rest(_held(problem, drum, placed, starts=True))
            if second.recommended is not None:
                message = f"no plan keeps the order at {center_id}; its starts were held instead"
                issues = (*issues, _issue("drum_starts_held", "drum", message[:MAX_TEXT_LENGTH]))
                result = second
    else:
        result = rest(problem)
    checked = _checked_on_original(prepared, result, issues, started)
    return checked.model_copy(update={"drum_pipeline": drum_pipeline})


def _argument_issue(problem: Problem, center_id: str, drum_share: float) -> ScheduleIssue | None:
    if center_id not in {center.id for center in problem.work_centers}:
        message = f"no work center {center_id}"[:MAX_TEXT_LENGTH]
        return _issue("unknown_drum_center", "center_id", message)
    if not 0.0 < drum_share < 1.0:
        return _issue("drum_share", "drum_share", f"must be between 0 and 1, got {drum_share}")
    return None


def _step_request(
    request: SolveRequest, problem: Problem, op_ids: frozenset[str] | None
) -> SolveRequest:
    """A request for a compiled `problem`: no overrides, and a frozen zone that pins nothing.

    The zone's pins are already in the problem; applying it again would undo the locks that
    won over it. Its tolerance stays, because churn is measured with it. `op_ids` limits the
    previous plan to the operations the problem has.
    """
    previous = request.previous_plan
    if previous is not None and op_ids is not None:
        kept = tuple(a for a in previous.assignments if a.operation_id in op_ids)
        previous = previous.model_copy(update={"assignments": kept})
    return SolveRequest(
        schema_version=request.schema_version,
        problem=problem,
        profile=_step_profile(request.profile, previous, drum_step=op_ids is not None),
        previous_plan=previous,
    )


def _step_profile(
    profile: SchedulingProfile, previous: PreviousPlan | None, *, drum_step: bool
) -> SchedulingProfile:
    zone = profile.frozen_zone
    if zone is not None:
        starts = (a.start for a in previous.assignments) if previous is not None else ()
        # The zone freezes starts strictly before `until`: none lies before the earliest.
        zone = FrozenZone(until=min(starts, default=0.0), tolerance=zone.tolerance)
    update: dict[str, object] = {"frozen_zone": zone}
    if drum_step:  # tails are estimates: they must not make the drum miss a hard horizon
        update["horizon_end"] = None
    return profile.model_copy(update=update)


# --- step 1: the drum problem ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Drum:
    """The declared center's machines and the operations that run on them."""

    machine_ids: frozenset[str]
    op_ids: frozenset[str]

    @classmethod
    def of(cls, problem: Problem, center_id: str) -> _Drum:
        machine_ids = frozenset(m.id for m in problem.machines if m.work_center_id == center_id)
        index = ProblemIndex.build(problem)
        ops = frozenset(op.id for op in index.ops if _on_drum(op, center_id, machine_ids))
        return cls(machine_ids, ops)


def _on_drum(op: OpData, center_id: str, machine_ids: frozenset[str]) -> bool:
    fixed = op.in_progress is not None or (op.pin is not None and op.pin.machine_id is not None)
    if not fixed and op.work_center_id != center_id:
        return False
    return any(option.machine_id in machine_ids for option in op.options)


@dataclass(frozen=True, slots=True)
class _Route:
    """The rest of the route as time around the drum operations, by op position."""

    ready: dict[int, float]
    """Earliest material of each drum operation."""
    between: dict[int, dict[int, float]]
    """Per drum operation, earlier drum operations and the time from their end, through others."""
    tails: dict[int, dict[int, float]]
    """Per drum operation, each job it feeds and the time from its end to that job's end."""


def _route(index: ProblemIndex, drum: frozenset[str]) -> _Route:
    on_drum = [op.id in drum for op in index.ops]
    order = _topological(index)
    slowdown = {m.id: _slowdown(m.calendar) for m in index.machines}
    working = [min(_duration(op, option, 1.0) for option in op.options) for op in index.ops]
    stretched = [
        min(_duration(op, option, slowdown[option.machine_id]) for option in op.options)
        for op in index.ops
    ]
    ready: dict[int, float] = {}
    between: dict[int, dict[int, float]] = {}
    placed: dict[int, Placed] = {}
    passed: dict[int, dict[int, float]] = {}
    for p in order:
        op = index.ops[p]
        gate = material_gate(op.release, ((lk, placed[lk.pred_pos]) for lk in op.predecessors))
        placed[p] = min((_alone(index, op, o, gate) for o in op.options), key=lambda at: at.end)
        through: dict[int, float] = {}
        for link in op.predecessors:
            if on_drum[p] and on_drum[link.pred_pos]:
                continue  # a direct link stays a link
            for source, lag in passed[link.pred_pos].items():
                through[source] = max(through.get(source, 0.0), lag + link.min_lag)
        if on_drum[p]:
            ready[p] = gate.ready
            between[p] = through
            passed[p] = {p: 0.0}
        else:
            passed[p] = {source: lag + working[p] for source, lag in through.items()}
    return _Route(ready, between, _tails(index, order, on_drum, stretched))


def _alone(index: ProblemIndex, op: OpData, option: OpOption, gate: Gate) -> Placed:
    """`op` at its earliest on `option`, by the calendars of the machine and the crews."""
    floor = _machine_floor(index, op, option)
    if op.in_progress is not None:
        end = floor + _duration(op, option, 1.0)
        return Placed(floor, end, option.fixed_seconds, option.unit_seconds)
    machine = index.machines[index.machine_pos[option.machine_id]]
    crews = (index.pools[need.pool_id].calendar for need in op.operator_needs)
    request = SlotRequest(
        op_id=op.id,
        run_seconds=option.run,
        earliest_start=floor,
        gate_ready=gate.ready,
        quantity=op.quantity,
        calendar=effective_calendar(machine.calendar, crews),
        shift_crossing=op.shift_crossing,
    )
    slot = first_slot(request)
    if slot is None:  # no open time is left: the second step refuses the operation by name
        start = max(floor, gate.ready)
        return Placed(start, start + option.run, option.fixed_seconds, option.unit_seconds)
    return Placed(slot.setup_end, slot.end, option.fixed_seconds, option.unit_seconds)


def _tails(
    index: ProblemIndex, order: Sequence[int], on_drum: Sequence[bool], durations: Sequence[float]
) -> dict[int, dict[int, float]]:
    """Per drum operation, job position -> longest way from its end to the job's end that
    passes no other drum operation."""
    after: dict[int, dict[int, float]] = {}
    for p in reversed(order):
        job_pos = index.ops[p].job_pos
        ends_job = all(index.ops[s].job_pos != job_pos for s in index.successors[p])
        ways: dict[int, float] = {job_pos: 0.0} if ends_job else {}
        for s in index.successors[p]:
            if on_drum[s]:
                continue
            lag = max(lk.min_lag for lk in index.ops[s].predecessors if lk.pred_pos == p)
            for job, rest in after[s].items():
                ways[job] = max(ways.get(job, 0.0), lag + durations[s] + rest)
        after[p] = ways
    return {p: ways for p, ways in after.items() if on_drum[p]}


def _topological(index: ProblemIndex) -> list[int]:
    waiting = [len(op.predecessors) for op in index.ops]
    order = [p for p, count in enumerate(waiting) if count == 0]
    for p in order:  # `order` grows while it is read: a queue without pops
        for s in index.successors[p]:
            waiting[s] -= 1
            if waiting[s] == 0:
                order.append(s)
    return order


def _duration(op: OpData, option: OpOption, slowdown: float) -> float:
    if op.in_progress is not None:
        return op.in_progress.remaining_seconds or 0.0
    return option.run * slowdown


def _machine_floor(index: ProblemIndex, op: OpData, option: OpOption) -> float:
    if op.in_progress is not None:
        return index.now
    available = index.machines[index.machine_pos[option.machine_id]].available_from
    earliest = op.pin.earliest_start if op.pin is not None else None
    return max(index.now, available, index.now if earliest is None else earliest)


def _slowdown(calendar: Calendar) -> float:
    """Span over working seconds of a calendar; 1 without one (as shifting bottleneck)."""
    if not calendar:
        return 1.0
    working = math.fsum(end - start for start, end in calendar)
    return (calendar[-1][1] - calendar[0][0]) / working


def _drum_problem(problem: Problem, drum: _Drum) -> Problem:
    """The drum operations and their tails as a problem of their own (module docstring)."""
    index = ProblemIndex.build(problem)
    route = _route(index, drum.op_ids)
    taken = {m.id for m in problem.machines} | {c.id for c in problem.work_centers}
    taken |= {op.id for job in problem.jobs for op in job.operations}
    prefix = TAIL_PREFIX
    while any(name.startswith(prefix) for name in taken):
        prefix += "-"
    tails: dict[int, list[Operation]] = {}
    for p, ways in route.tails.items():
        for job_pos, seconds in ways.items():
            if seconds > 0:
                name = f"{prefix}-{sum(map(len, tails.values()))}"
                tail = _tail_operation(name, prefix, index.op_ids[p], seconds)
                tails.setdefault(job_pos, []).append(tail)
    originals = {op.id: op for job in problem.jobs for op in job.operations}
    jobs_by_id = {job.id: job for job in problem.jobs}
    jobs = []
    for job_pos, job in enumerate(index.jobs):
        own = [
            _drum_operation(originals[index.op_ids[p]], p, index, route, drum.machine_ids)
            for p in job.ops
            if p in route.ready
        ]
        operations = (*own, *tails.get(job_pos, ()))
        if operations:
            jobs.append(jobs_by_id[job.id].model_copy(update={"operations": operations}))
    tail_machines = [
        Machine(id=op.options[0].machine_id, work_center_id=prefix)
        for ops in tails.values()
        for op in ops
    ]
    machines = [m for m in problem.machines if m.id in drum.machine_ids]
    return problem.model_copy(
        update={
            "horizon_end": None,
            "jobs": tuple(jobs),
            "machines": (*machines, *tail_machines),
            "work_centers": (*problem.work_centers, WorkCenter(id=prefix)),
        }
    )


def _tail_operation(name: str, center_id: str, after: str, seconds: float) -> Operation:
    option = ProcessingOption(
        machine_id=name,
        fixed_seconds=round(seconds, DECIMALS),
        unit_seconds=0.0,
        preference_cost=0.0,
    )
    return Operation(
        id=name,
        work_center_id=center_id,
        quantity=1.0,
        options=(option,),
        predecessors=(Precedence(operation_id=after),),
    )


def _drum_operation(
    op: Operation, p: int, index: ProblemIndex, route: _Route, machine_ids: frozenset[str]
) -> Operation:
    """`op` on the drum's machines only, its other predecessors turned into a head and lags.

    Of a direct link and a longer way through other operations, the longer one stays.
    """
    drum_ids = {index.op_ids[q] for q in route.ready}
    links = {lk.operation_id: lk for lk in op.predecessors if lk.operation_id in drum_ids}
    for source, seconds in route.between[p].items():
        op_id, lag = index.op_ids[source], round(seconds, DECIMALS)
        if op_id not in links or lag > links[op_id].min_lag:
            links[op_id] = Precedence(operation_id=op_id, min_lag=lag)
    return op.model_copy(
        update={
            "options": tuple(o for o in op.options if o.machine_id in machine_ids),
            "predecessors": tuple(links.values()),
            "ready_time": round(route.ready[p], DECIMALS),
        }
    )


# --- step 2: hold the drum -------------------------------------------------------------------


def _held(
    problem: Problem, drum: _Drum, placed: dict[str, Assignment], *, starts: bool = False
) -> Problem:
    """`problem` with each waiting drum operation on its machine, behind the one before it there.

    An operation with a latest start of its own (a lock or the frozen zone) keeps that window
    and stands outside the order: the others go around it. With `starts` each operation is held
    at its earliest start instead of in the order.
    """
    before = {} if starts else _before_on_drum(ProblemIndex.build(problem), drum, placed)

    def held(op: Operation) -> Operation:
        if op.id not in drum.op_ids or op.status.state == "in_progress":
            return op
        spot = placed[op.id]
        pin = (op.pin or Pin(machine_id=spot.machine_id)).model_copy(
            update={"machine_id": spot.machine_id}
            | ({"earliest_start": spot.start} if starts else {})
        )
        known = {link.operation_id for link in op.predecessors}
        order = (Precedence(operation_id=b) for b in before.get(op.id, ()) if b not in known)
        return op.model_copy(update={"pin": pin, "predecessors": (*op.predecessors, *order)})

    jobs = tuple(
        job.model_copy(update={"operations": tuple(held(op) for op in job.operations)})
        for job in problem.jobs
    )
    return problem.model_copy(update={"jobs": jobs})


def _before_on_drum(
    index: ProblemIndex, drum: _Drum, placed: dict[str, Assignment]
) -> dict[str, tuple[str, ...]]:
    """Per drum operation, the operation or the whole batch just before it on its machine."""
    route_order = {index.op_ids[p]: place for place, p in enumerate(_topological(index))}
    free = [
        placed[op.id]
        for op in index.ops
        if op.id in drum.op_ids and (op.pin is None or op.pin.latest_start is None)
    ]
    # Equal times are possible without run time: the route then decides, so no circle can form.
    free.sort(key=lambda a: (a.start, a.end, route_order[a.operation_id]))
    groups: dict[str, list[tuple[str | None, list[str]]]] = {}
    for a in free:
        on_machine = groups.setdefault(a.machine_id, [])
        if a.batch_id is not None and on_machine and on_machine[-1][0] == a.batch_id:
            on_machine[-1][1].append(a.operation_id)
        else:
            on_machine.append((a.batch_id, [a.operation_id]))
    return {
        op_id: tuple(earlier)
        for on_machine in groups.values()
        for (_, earlier), (_, later) in pairwise(on_machine)
        for op_id in later
    }


# --- result ----------------------------------------------------------------------------------


def _issue(code: str, path: str, message: str) -> ScheduleIssue:
    return ScheduleIssue(code=code, path=path, message=message)


def _drum_issues(result: PortfolioResult) -> tuple[ScheduleIssue, ...]:
    """Every issue of the drum step, its path under `drum.`."""
    found = [i for c in result.candidates if not c.verified for i in c.issues]
    return tuple(
        i.model_copy(update={"path": f"drum.{i.path}"[:MAX_TEXT_LENGTH]})
        for i in (*found, *result.issues)
    )


def _checked_on_original(
    prepared: Prepared,
    result: PortfolioResult,
    drum_issues: tuple[ScheduleIssue, ...],
    started: float,
) -> PortfolioResult:
    """`result` with every verified candidate verified and measured again on the request."""
    compiled = prepared.compiled
    if compiled is None:
        raise AssertionError("a refused request never reaches the second step")
    spec = result.effective_objective
    profile = compiled.profile.model_copy(update={"objective": spec})
    original = replace(prepared, compiled=compiled.model_copy(update={"profile": profile}))
    candidates = tuple(_rechecked(original, c) if c.verified else c for c in result.candidates)
    verified = {c.id: c.objective_values for c in candidates if c.verified}
    issues = (*drum_issues, *result.issues)
    if result.recommended is not None and not verified:
        message = "no plan of the second step holds on the original request"
        issues = (*issues, _issue("no_verified_candidate", "candidates", message))
    best = rank(verified, spec, reference=next(iter(verified)))[0] if verified else None
    return result.model_copy(
        update={
            "candidates": candidates,
            "menu": menu(verified, compiled.profile.menu_axes),
            "recommended": best,
            "issues": issues,
            "elapsed_seconds": time.monotonic() - started,
        }
    )


def _rechecked(original: Prepared, candidate: Candidate) -> Candidate:
    checked = check_solved(original, candidate.schedule)
    return candidate.model_copy(
        update={
            "verified": checked.verified,
            "objective_values": checked.objective_values,
            "issues": checked.issues,
        }
    )


def _refused(
    request: SolveRequest, issues: Sequence[ScheduleIssue], started: float
) -> PortfolioResult:
    """A result without candidates that names why there is no plan."""
    return PortfolioResult(
        candidates=(),
        menu=(),
        recommended=None,
        effective_objective=request.profile.objective,
        load_ratio=None,
        issues=tuple(issues),
        elapsed_seconds=time.monotonic() - started,
    )
