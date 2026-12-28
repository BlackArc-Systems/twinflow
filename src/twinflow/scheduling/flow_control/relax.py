"""Is a center really free when the drum says so? The load check beside the drum (COMP-007).

Rope dates and promise dates look at the drum only and take every other center as free. That
holds while those centers have capacity to spare, so a center over `LOAD_LIMIT` gets a warning.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from twinflow.scheduling.calendar_math import work_seconds
from twinflow.scheduling.kernel.index import OpData, ProblemIndex
from twinflow.scheduling.kernel.stats import InstanceStats
from twinflow.scheduling.model import SolveRequest
from twinflow.scheduling.overrides import apply_overrides

LOAD_LIMIT = 0.85
"""Load share above which a center gets a warning."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CenterLoad:
    """`share` is work over open time; `math.inf` for work in a center that is never open."""

    center_id: str
    work_seconds: float
    open_seconds: float
    share: float
    over_limit: bool


def center_loads(
    request: SolveRequest, until: float, *, limit: float = LOAD_LIMIT
) -> tuple[CenterLoad, ...]:
    """The load of every center from now to `until`, by center id.

    The work is that of the orders due by `until` and of those without a due date, on the
    fastest machine of the center. Where setups depend on the order of the jobs, each step
    counts the mean setup. Orders on hold do not count.
    """
    index = ProblemIndex.build(apply_overrides(request).problem)
    return tuple(
        _center_load(index, center, until, limit) for center in sorted(index.center_machines)
    )


def _center_load(index: ProblemIndex, center: str, until: float, limit: float) -> CenterLoad:
    machines = index.machines_of(center)
    setup = InstanceStats.for_center(index, center, index.now).sbar
    work = math.fsum(
        _op_seconds(op, frozenset(machines), setup)
        for op in index.ops
        if op.work_center_id == center and _is_due(index, op, until)
    )
    calendars = (index.machines[index.machine_pos[machine]].calendar for machine in machines)
    open_time = math.fsum(work_seconds(calendar, index.now, until) for calendar in calendars)
    share = work / open_time if open_time > 0 else (math.inf if work > 0 else 0.0)
    return CenterLoad(
        center_id=center,
        work_seconds=work,
        open_seconds=open_time,
        share=share,
        over_limit=share > limit,
    )


def _is_due(index: ProblemIndex, op: OpData, until: float) -> bool:
    due = index.jobs[op.job_pos].due
    return due is None or due <= until


def _op_seconds(op: OpData, machines: frozenset[str], setup: float) -> float:
    if op.in_progress is not None:
        return op.in_progress.remaining_seconds or 0.0
    own = [option.run for option in op.options if option.machine_id in machines]
    return min(own or [option.run for option in op.options]) + setup
