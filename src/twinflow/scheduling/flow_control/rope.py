"""The drum's own schedule, and the release dates that follow from it (Drumbeat COMP-007).

The shop declares its slowest center, or one machine, as the drum. `solve_with_drum` plans it;
`drum_slots` reads that plan as rows. The rope ties release to the drum: `rope_date` walks back
from each drum slot of an order through the steps before it, then takes off one buffer. The
buffer is that of the whole order (`buffer_size`), so buffer math keeps one home.

Nothing here moves a planned step. A slot says when a lock, the frozen zone or a running step
keeps it in place.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from twinflow.scheduling.flow_control.buffers import (
    BufferSettings,
    FlowJob,
    buffer_size,
    release_date,
    route_predecessors,
)
from twinflow.scheduling.model import Machine, Operation, Problem, Schedule, SolveRequest
from twinflow.scheduling.overrides import apply_overrides


class UnknownDrum(ValueError):
    """The declared drum is no work center and no machine of the shop."""

    def __init__(self, drum: str) -> None:
        super().__init__(f"no work center or machine {drum}")
        self.drum = drum


@dataclass(frozen=True, slots=True, kw_only=True)
class DrumSlot:
    """One planned step at the drum. `kept`: it is running, locked or frozen at its start."""

    order: str
    step: str
    machine: str
    start: float
    end: float
    kept: bool


def drum_machines(problem: Problem, drum: str) -> tuple[Machine, ...]:
    """The machines of center `drum`, or else the machine `drum`; UnknownDrum without either."""
    found = tuple(m for m in problem.machines if m.work_center_id == drum)
    found = found or tuple(m for m in problem.machines if m.id == drum)
    if not found:
        raise UnknownDrum(drum)
    return found


def drum_slots(request: SolveRequest, schedule: Schedule, drum: str) -> tuple[DrumSlot, ...]:
    """The drum's part of `schedule`, a verified plan of `request`, by start and machine.

    `step` is the operation id, and `order` the job id: a split order gives the ids of its parts.
    """
    machines = {machine.id for machine in drum_machines(request.problem, drum)}
    owners = {
        op.id: (job.id, _is_kept(op))
        for job in apply_overrides(request).problem.jobs
        for op in job.operations
    }
    slots = []
    for placed in schedule.assignments:
        if placed.machine_id in machines:
            order, kept = owners[placed.operation_id]
            slots.append(
                DrumSlot(
                    order=order,
                    step=placed.operation_id,
                    machine=placed.machine_id,
                    start=placed.start,
                    end=placed.end,
                    kept=kept,
                )
            )
    return tuple(sorted(slots, key=lambda s: (s.start, s.machine, s.end, s.step)))


def rope_date(
    job: FlowJob, slots: Mapping[str, float], settings: BufferSettings, at: float
) -> float | None:
    """When to release `job`: one buffer before the work in front of its drum slot must start.

    `slots` maps the `step_id` of each drum step to its planned start. With several, the one
    that asks for the earliest release rules. Without any, the due date rules, as in
    `release_date`. The answer reads the same: `-math.inf` when it lies before `at`, and None
    when the order has no slot and no due date. `rope_settings` picks the buffer.
    """
    settings = rope_settings(settings, at_drum=bool(slots))
    if not slots:
        return release_date(job, settings, at)
    fixed = replace(settings, ratio=None, shipping_buffer_seconds=buffer_size(job, settings))
    dates = [
        release_date(_until_step(job, step, start), fixed, at) for step, start in slots.items()
    ]
    return min(date for date in dates if date is not None)


def rope_settings(settings: BufferSettings, *, at_drum: bool) -> BufferSettings:
    """The buffer of an order under the rope, unless it has its own ratio.

    An order at the drum takes the constraint buffer first. One that does not visit the drum
    takes it only when the settings hold no other buffer.
    """
    fixed = settings.constraint_buffer_seconds
    other = settings.ratio is not None or settings.shipping_buffer_seconds is not None
    if fixed is None or (other and not at_drum):
        return settings
    return replace(settings, ratio=None, shipping_buffer_seconds=fixed)


def _is_kept(op: Operation) -> bool:
    pinned = op.pin is not None and op.pin.earliest_start is not None
    return pinned or op.status.state == "in_progress"


def _until_step(job: FlowJob, step_id: str, start: float) -> FlowJob:
    """The route up to `step_id`, due when that step starts.

    The step stays without its time: its calendar counts the buffer when nothing is before it.
    """
    links = route_predecessors(job.steps)
    needed: set[str] = set()
    waiting = [step_id]
    while waiting:
        current = waiting.pop()
        if current not in needed:
            needed.add(current)
            waiting.extend(links[current])
    steps = []
    for step in job.steps:
        if step.step_id in needed:
            named = replace(step, predecessors=links[step.step_id])
            if step.step_id == step_id:
                named = replace(named, setup_seconds=0.0, run_seconds=0.0, move_seconds=0.0)
            steps.append(named)
    return FlowJob(job_id=job.job_id, due=start, steps=tuple(steps))
