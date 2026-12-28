"""What runs next at one work center: its waiting steps in rule order, and what is not ready.

A step waits at its primary center once its order is released, its earlier steps are done and
its material is there. The standard queue time never hides a step: the job is in the queue now.
Times are seconds from `as_of`; a caller turns them into text.

| Rule | Runs first |
|---|---|
| `critical_ratio` | the smallest (time to the due date) / (work left), negative once overdue |
| `edd` | the earliest due date |
| `fifo` | the earliest release date, however long ago |
| `spt` | the shortest setup plus run time of this step |

Work left is this step plus every step that follows from it, each once. Steps side by side do
not count, so it is not `ProblemIndex.remaining_shortest_run`. A step with no ratio (no due date
or no work left) goes last. A tie goes to the lower order number, read as a number, then to the
earlier step.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from twinflow.erp._jobs import JobHead, job_heads, jobs_order
from twinflow.erp._routes import is_live, live_predecessors
from twinflow.erp.materials import MaterialPlan, material_ready_times
from twinflow.erp.profile import ErpPolicy
from twinflow.erp.schema import ErpSnapshot, OrderOperation
from twinflow.scheduling import id_key
from twinflow.scheduling.model import Job, Operation, Problem

__all__ = ["QUEUE_RULES", "CenterQueue", "QueuedStep", "WaitingStep", "center_queue"]

QueueRule = Literal["critical_ratio", "edd", "fifo", "spt"]
QUEUE_RULES: tuple[str, ...] = get_args(QueueRule)

NotReadyCause = Literal["on_hold", "running", "earlier_steps", "release_date", "material"]


@dataclass(frozen=True)
class QueuedStep:
    """A step that can start now. `seconds` is setup plus run on the center's fastest machine."""

    order: str
    step: str
    sequence: int
    seconds: float
    work_left: float
    due: float | None
    due_day: dt.date | None
    release_day: dt.date | None


@dataclass(frozen=True)
class WaitingStep:
    """A step that cannot start now, and the first reason that applies."""

    order: str
    step: str
    cause: NotReadyCause
    earlier_steps: tuple[str, ...] = ()
    release_day: dt.date | None = None
    material_ready: float | None = None


@dataclass(frozen=True)
class CenterQueue:
    """`ready` in rule order; `waiting` by order number, then step sequence."""

    ready: tuple[QueuedStep, ...]
    waiting: tuple[WaitingStep, ...]


def center_queue(
    snapshot: ErpSnapshot, policy: ErpPolicy, problem: Problem, center: str, rule: str
) -> CenterQueue:
    """The queue of `center`. `problem` is the one built from `snapshot` under `policy`."""
    heads = job_heads(snapshot, policy)
    materials = material_ready_times(snapshot, jobs_order(heads, policy), policy)
    jobs = {job.id: job for job in problem.jobs}
    today = snapshot.as_of.astimezone(ZoneInfo(snapshot.plant_timezone)).date()
    ready: list[QueuedStep] = []
    waiting: list[WaitingStep] = []
    for head in sorted(heads, key=lambda head: id_key(head.order.id, "number")):
        steps = list(_steps_at(head, center))
        if not steps:
            continue
        before = live_predecessors(head.order.operations)
        job = jobs[head.order.id]
        operations = {op.id: op for op in job.operations}
        work_left = _work_left(job)
        for step in steps:
            blocked = _not_ready(head, step, before[step.op_id], materials, today)
            if blocked is not None:
                waiting.append(blocked)
                continue
            operation_id = f"{job.id}:{step.op_id}"
            ready.append(
                QueuedStep(
                    order=job.id,
                    step=step.op_id,
                    sequence=step.sequence,
                    seconds=_shortest(operations[operation_id]),
                    work_left=work_left[operation_id],
                    due=job.due,
                    due_day=head.due_day,
                    release_day=head.order.release_date,
                )
            )
    # `ready` is in tie order already, and the sort is stable.
    return CenterQueue(
        ready=tuple(sorted(ready, key=lambda step: _priority(step, rule))), waiting=tuple(waiting)
    )


def _steps_at(head: JobHead, center: str) -> Iterator[OrderOperation]:
    for op in sorted(head.order.operations, key=lambda op: (op.sequence, op.op_id)):
        if is_live(op) and op.outside is None and op.work_center_id == center:
            yield op


def _not_ready(
    head: JobHead,
    step: OrderOperation,
    earlier: tuple[str, ...],
    materials: MaterialPlan,
    today: dt.date,
) -> WaitingStep | None:
    """The first reason why `step` cannot start now; None when it can."""
    order = head.order
    if head.held or order.id in materials.held_orders:
        return WaitingStep(order.id, step.op_id, "on_hold")
    if step.status == "in_process":
        return WaitingStep(order.id, step.op_id, "running")
    if earlier:
        return WaitingStep(order.id, step.op_id, "earlier_steps", earlier_steps=earlier)
    if order.release_date is not None and order.release_date > today:
        return WaitingStep(order.id, step.op_id, "release_date", release_day=order.release_date)
    material = max(materials.ready.get((order.id, op_id), 0.0) for op_id in (None, step.op_id))
    if material > 0:
        return WaitingStep(order.id, step.op_id, "material", material_ready=material)
    return None


def _priority(step: QueuedStep, rule: str) -> float:
    """The smallest goes first."""
    if rule == "spt":
        return step.seconds
    if rule == "fifo":
        return math.inf if step.release_day is None else step.release_day.toordinal()
    if step.due is None:
        return math.inf
    if rule == "edd":
        return step.due
    return step.due / step.work_left if step.work_left else math.inf


def _shortest(operation: Operation) -> float:
    """Setup plus run on the fastest machine of the step's own center, or else of any other."""
    own = [option for option in operation.options if option.work_center_id is None]
    return min(
        option.fixed_seconds + operation.quantity * option.unit_seconds
        for option in own or operation.options
    )


def _work_left(job: Job) -> dict[str, float]:
    """Work of each step plus every step that follows from it. A job lists earlier steps first."""
    seconds = {op.id: _shortest(op) for op in job.operations}
    following: dict[str, set[str]] = {op.id: {op.id} for op in job.operations}
    for op in reversed(job.operations):
        for link in op.predecessors:
            following[link.operation_id] |= following[op.id]
    # `fsum` is exact, so the order of a set never shows in the sum.
    return {
        op_id: math.fsum(seconds[other] for other in others) for op_id, others in following.items()
    }
