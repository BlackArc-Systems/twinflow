"""What to run next at one center, and which orders are worst off (COMP-004).

The rank: the running step, then orders with no buffer left (most used first), then the highest
threat level. A tie goes to the earliest due date, then to the lowest order number. An order
without a due date has no buffer status, so it comes last. Missing material never changes a rank.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from twinflow.scheduling.flow_control.buffers import (
    BufferSettings,
    BufferStatus,
    FlowJob,
    buffer_status,
)
from twinflow.scheduling.flow_control.release import MissingItem, missing_after
from twinflow.scheduling.kernel.id_order import IdKey, id_key

DIGITS = 9
"""Shares are compared to this many places, so float noise never decides a rank."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CenterStep:
    """A step that can run now, or runs, at the center. `next_center` None: the end or a vendor."""

    job: FlowJob
    step: str
    next_center: str | None
    running: bool
    missing: tuple[MissingItem, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class DispatchRow:
    """`status` is None without a due date; `missing` is the item the step waits for."""

    work: CenterStep
    status: BufferStatus | None
    missing: MissingItem | None


def dispatch_rows(
    work: Iterable[CenterStep], settings: BufferSettings, at: float = 0.0
) -> tuple[DispatchRow, ...]:
    """The steps in the order to run them. Steps that tie in full keep the order given."""
    rows = [
        DispatchRow(
            work=step,
            status=buffer_status(step.job, settings, at),
            missing=missing_after(step.missing, at),
        )
        for step in work
    ]
    return tuple(sorted(rows, key=_rank))


def worst_first(
    jobs: Iterable[FlowJob], settings: BufferSettings, at: float = 0.0
) -> tuple[tuple[FlowJob, BufferStatus], ...]:
    """Each job with its buffer: past due first, then by share used. Needs a due date."""
    found = [(job, buffer_status(job, settings, at)) for job in jobs]
    dated = [(job, status) for job, status in found if status is not None]
    return tuple(sorted(dated, key=lambda pair: _worst(*pair)))


def _rank(row: DispatchRow) -> tuple[bool, tuple[float, float], float, IdKey]:
    job = row.work.job
    return not row.work.running, _threat(row.status), _due(job), id_key(job.job_id, "number")


def _threat(status: BufferStatus | None) -> tuple[float, float]:
    if status is None:
        return 2, 0.0
    if status.threat_level == math.inf:
        return 0, -round(status.used, DIGITS)
    return 1, -round(status.threat_level, DIGITS)


def _worst(job: FlowJob, status: BufferStatus) -> tuple[bool, float, float, IdKey]:
    used = -round(status.used, DIGITS)
    return status.zone != "black", used, _due(job), id_key(job.job_id, "number")


def _due(job: FlowJob) -> float:
    return math.inf if job.due is None else job.due
