"""A plan in a few numbers, to compare two plans of almost the same work.

Hours are working time on a machine, setup and run, without breaks. Overtime is the part of it
inside the priced windows of the machine's calendar (`Calendar.overtime`): time worked, not time
paid for an idle crew. A batch counts once, however many operations it holds.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from twinflow.scheduling.calendar_math import intersect, work_seconds
from twinflow.scheduling.explain import late_jobs
from twinflow.scheduling.model import CompiledProblem, Schedule
from twinflow.scheduling.timeline import effective_calendar

__all__ = ["PlanFigures", "plan_figures"]


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanFigures:
    """`overtime_pay_seconds` weighs each overtime second by the price of its window.

    `on_time_share` is over the planned jobs that have a due date, None when there are none.
    `center_seconds` is the work at the center asked for, None when none was.
    """

    late: tuple[str, ...]
    on_time_share: float | None
    overtime_seconds: float
    overtime_pay_seconds: float
    center_seconds: float | None


def plan_figures(
    problem: CompiledProblem, schedule: Schedule, center: str | None = None
) -> PlanFigures:
    """The figures of a whole plan. `center` is the work center whose hours count."""
    shop = problem.problem
    calendars = {calendar.id: calendar for calendar in shop.calendars}
    machines = {machine.id: machine for machine in shop.machines}
    pools = {pool.id: pool.calendar_id for pool in shop.operator_pools}
    operations = {op.id: op for job in shop.jobs for op in job.operations}
    due = {op.id: job.id for job in shop.jobs if job.due is not None for op in job.operations}
    spans = {(a.machine_id, a.start, a.end): a.operation_id for a in schedule.assignments}
    worked, paid, at_center = [], [], []
    for (machine_id, start, end), operation_id in spans.items():
        machine = machines[machine_id]
        calendar = calendars[machine.calendar_id] if machine.calendar_id else None
        crews = (pools[need.pool_id] for need in operations[operation_id].operator_needs)
        crew_hours = [calendars[crew].intervals for crew in crews if crew is not None]
        hours = effective_calendar(None if calendar is None else calendar.intervals, crew_hours)
        if machine.work_center_id == center:
            at_center.append(work_seconds(hours, start, end))
        for window in calendar.overtime if calendar else ():
            open_hours = intersect(((window.start, window.end),), hours)
            seconds = work_seconds(open_hours, start, end)
            worked.append(seconds)
            paid.append(seconds * window.cost_multiplier)
    late = tuple(job.job_id for job in late_jobs(problem, schedule))
    promised = {due[a.operation_id] for a in schedule.assignments if a.operation_id in due}
    return PlanFigures(
        late=late,
        on_time_share=1 - len(late) / len(promised) if promised else None,
        overtime_seconds=math.fsum(worked),
        overtime_pay_seconds=math.fsum(paid),
        center_seconds=None if center is None else math.fsum(at_center),
    )
