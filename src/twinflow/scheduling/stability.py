"""Schedule stability: how much of the previous plan a new schedule moved.

`churn_percent` is 100 x moved operations / previous operations that are still open. "Moved"
is `ObjectiveKind.CHURN` itself, read from `objectives.evaluate`: the machine changed, or the
start moved by more than the tolerance. So an operation in progress counts as moved when its
previous start is further than the tolerance from `now`, where every plan places it.

Pure: no clock, no I/O.
"""

from __future__ import annotations

from twinflow.scheduling.model import (
    CompiledProblem,
    FrozenZone,
    ObjectiveKind,
    PreviousPlan,
    Problem,
    Schedule,
    SchedulingProfile,
    SolveRequest,
)
from twinflow.scheduling.objectives import evaluate
from twinflow.scheduling.overrides import apply_overrides


def churn_percent(
    request_or_problem: SolveRequest | CompiledProblem | Problem,
    previous_plan: PreviousPlan,
    schedule: Schedule,
    tolerance: float,
) -> float:
    """Percent (0 to 100) of the still-open operations of `previous_plan` that moved.

    Open means in the problem, not done, and of a job that is neither done nor held. A
    request is compiled first, so its hold and split overrides count. `tolerance` is in
    seconds and replaces the profile's frozen-zone tolerance. 0.0 when nothing of the
    previous plan is still open, an empty previous plan included: nothing could move.

    `schedule` must have passed the verifier, as for `objectives.evaluate`.
    """
    compiled = _compiled(request_or_problem)
    open_ops = {
        operation.id
        for job in compiled.problem.jobs
        if job.status == "open" and job.id not in compiled.held_job_ids
        for operation in job.operations
        if operation.status.state != "done"
    }
    still_open = sum(a.operation_id in open_ops for a in previous_plan.assignments)
    if still_open == 0:
        return 0.0
    # Churn reads its tolerance from the frozen zone; `until` plays no part in it.
    zone = FrozenZone(until=compiled.problem.now, tolerance=tolerance)
    profile = compiled.profile.model_copy(update={"frozen_zone": zone})
    measured = compiled.model_copy(update={"profile": profile})
    moved = evaluate(measured, schedule, previous_plan)[ObjectiveKind.CHURN]
    return 100.0 * moved / still_open


def _compiled(source: SolveRequest | CompiledProblem | Problem) -> CompiledProblem:
    if isinstance(source, CompiledProblem):
        return source
    if isinstance(source, SolveRequest):
        return apply_overrides(source)
    return CompiledProblem(problem=source, profile=SchedulingProfile())
