"""What the flow layer returns: plain rows, named issues and the source of every answer.

Times leave as ISO text in plant time. Every other number leaves as a decimal string with
three decimal places, rounded half to even.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

import twinflow
from twinflow.erp.build import VendorSwap
from twinflow.erp.issues import ErpIssue
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.policy import PolicyRef, SchedulingPolicy, policy_ref
from twinflow.scheduling import (
    CompiledProblem,
    Id,
    PreviousAssignment,
    PreviousPlan,
    Schedule,
    ScheduleIssue,
    late_jobs,
)

ENGINE = "twinflow"
PLACES = Decimal("0.001")
HOUR_PLACES = Decimal("0.01")
SECONDS_PER_HOUR = Decimal(3600)
Severity = Literal["hard", "soft"]


class _Answer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Source(_Answer):
    """Where an answer came from. The same inputs always give the same `run_id`."""

    engine: str
    version: str
    run_id: str
    method: str
    as_of: str
    policy: PolicyRef


class Issue(_Answer):
    """A named problem. `record` is the number of the record at fault, when one is."""

    code: str
    severity: Severity
    message: str
    record: str | None = None


class StepRef(_Answer):
    """One step of an order, by the numbers a planner knows."""

    order: Id
    step: Id


class PlanRow(_Answer):
    """One step of an order on a machine."""

    order: str
    step: str
    center: str
    machine: str
    start: str
    setup_end: str
    finish: str


class SwappedVendor(_Answer):
    """Outside work planned at another vendor than the one on the order, and why."""

    order: str
    step: str
    from_vendor: str
    to_vendor: str
    from_lead_seconds: str
    to_lead_seconds: str
    reason: str


class LateOrder(_Answer):
    order: str
    due: str
    finish: str
    seconds_late: str


class PlantClock:
    """Engine seconds from `as_of` to ISO text in plant time, and back."""

    def __init__(self, as_of: datetime, plant_timezone: str) -> None:
        self._as_of = as_of.astimezone(UTC)
        self._zone = ZoneInfo(plant_timezone)

    @classmethod
    def of(cls, snapshot: ErpSnapshot) -> PlantClock:
        return cls(snapshot.as_of, snapshot.plant_timezone)

    def text(self, seconds: float) -> str:
        moment = self._as_of + timedelta(seconds=seconds)
        return moment.astimezone(self._zone).isoformat()

    def seconds(self, text: str) -> float:
        return (datetime.fromisoformat(text) - self._as_of).total_seconds()


class Evidence(_Answer):
    """The engine's own problem and schedule behind a plan, kept to explain it."""

    compiled: CompiledProblem
    schedule: Schedule
    as_of: datetime
    plant_timezone: str

    def clock(self) -> PlantClock:
        return PlantClock(self.as_of, self.plant_timezone)

    def step_names(self) -> dict[str, tuple[str, str]]:
        """The order and step number behind each engine operation id."""
        return {
            op.id: (job.id, op.id.removeprefix(operation_id(job.id, "")))
            for job in self.compiled.problem.jobs
            for op in job.operations
        }


class PlanAnswer(_Answer):
    """A verified plan, or the named issues that prevent one.

    `evidence` stays out of the JSON. A caller that stores a plan and wants to explain it
    later stores the evidence too and puts it back with `model_copy`.
    """

    status: Literal["planned", "refused"]
    rows: tuple[PlanRow, ...] = ()
    late_orders: tuple[LateOrder, ...] = ()
    vendor_swaps: tuple[SwappedVendor, ...] = ()
    released_from_frozen: tuple[StepRef, ...] = ()
    """Steps inside the frozen window that could not keep their place."""
    metrics: dict[str, str] = Field(default_factory=dict)
    issues: tuple[Issue, ...] = ()
    source: Source
    evidence: Evidence | None = Field(default=None, exclude=True, repr=False)


def refused(issues: Iterable[Issue], source: Source) -> PlanAnswer:
    """No plan, only the named reasons."""
    return PlanAnswer(status="refused", issues=tuple(issues), source=source)


def number_text(value: float) -> str:
    return str(Decimal(repr(value)).quantize(PLACES, rounding=ROUND_HALF_EVEN))


def hours_text(seconds: float) -> str:
    """Seconds as hours, to two places, rounded half to even."""
    hours = Decimal(repr(seconds)) / SECONDS_PER_HOUR
    return f"{hours.quantize(HOUR_PLACES, rounding=ROUND_HALF_EVEN)} hours"


def operation_id(order: str, step: str) -> str:
    """The engine's id of one step, as the ERP builder makes it."""
    return f"{order}:{step}"


def source_for(
    snapshot: ErpSnapshot, policy: SchedulingPolicy, method: str, inputs: Mapping[str, Any]
) -> Source:
    """The source block; `run_id` hashes the engine version, the policy and `inputs`."""
    ref = policy_ref(policy)
    text = json.dumps([twinflow.__version__, ref.digest, inputs], sort_keys=True)
    return Source(
        engine=ENGINE,
        version=twinflow.__version__,
        run_id=hashlib.sha256(text.encode()).hexdigest(),
        method=method,
        as_of=PlantClock.of(snapshot).text(0.0),
        policy=ref,
    )


def plan_rows(evidence: Evidence) -> list[PlanRow]:
    """The schedule by center, machine and start."""
    compiled, schedule = evidence.compiled, evidence.schedule
    clock, names = evidence.clock(), evidence.step_names()
    centers = {machine.id: machine.work_center_id for machine in compiled.problem.machines}
    ordered = sorted(
        schedule.assignments,
        key=lambda a: (centers[a.machine_id], a.machine_id, a.start, a.end, a.operation_id),
    )
    return [
        PlanRow(
            order=names[a.operation_id][0],
            step=names[a.operation_id][1],
            center=centers[a.machine_id],
            machine=a.machine_id,
            start=clock.text(a.start),
            setup_end=clock.text(a.setup_end),
            finish=clock.text(a.end),
        )
        for a in ordered
    ]


def released_steps(evidence: Evidence) -> list[StepRef]:
    names = evidence.step_names()
    released = evidence.compiled.released_from_frozen
    return [
        StepRef(order=order, step=step) for order, step in sorted(map(names.__getitem__, released))
    ]


def swapped_vendors(
    snapshot: ErpSnapshot, policy: SchedulingPolicy, swaps: Iterable[VendorSwap]
) -> list[SwappedVendor]:
    """The builder's vendor swaps by order and step, each with the setting that allowed it."""
    names = {
        operation_id(order.id, step.op_id): (order.id, step.op_id)
        for order in snapshot.production_orders
        for step in order.operations
    }
    setting = f"constraints.outside_vendor_swap = {policy.constraints.outside_vendor_swap}"
    rows = []
    for swap in swaps:
        order, step = names[swap.operation_id]
        rows.append(
            SwappedVendor(
                order=order,
                step=step,
                from_vendor=swap.from_vendor_id,
                to_vendor=swap.to_vendor_id,
                from_lead_seconds=number_text(swap.from_lead_seconds),
                to_lead_seconds=number_text(swap.to_lead_seconds),
                reason=(
                    f"{swap.to_vendor_id} takes {hours_text(swap.to_lead_seconds)} and "
                    f"{swap.from_vendor_id} takes {hours_text(swap.from_lead_seconds)}; {setting}."
                ),
            )
        )
    return rows


def late_orders(evidence: Evidence) -> list[LateOrder]:
    clock = evidence.clock()
    return [
        LateOrder(
            order=late.job_id,
            due=clock.text(late.due),
            finish=clock.text(late.completion),
            seconds_late=number_text(late.seconds_late),
        )
        for late in late_jobs(evidence.compiled, evidence.schedule)
    ]


def engine_previous_plan(answer: PlanAnswer, clock: PlantClock) -> PreviousPlan:
    """A released plan as the engine reads it, with times counted from the new `as_of`."""
    return PreviousPlan(
        plan_id=answer.source.run_id,
        problem_digest=answer.source.run_id,
        assignments=tuple(
            PreviousAssignment(
                operation_id=operation_id(row.order, row.step),
                machine_id=row.machine,
                start=clock.seconds(row.start),
            )
            for row in answer.rows
        ),
    )


def erp_issues(found: Iterable[ErpIssue]) -> list[Issue]:
    return [
        Issue(
            code=issue.code,
            severity=issue.severity,
            message=issue.message,
            record=" ".join(issue.lineage.key) if issue.lineage else None,
        )
        for issue in found
    ]


def engine_issues(found: Iterable[ScheduleIssue], severity: Severity) -> list[Issue]:
    """Engine issues without repeats: several pipelines often report the same one."""
    unique = dict.fromkeys((issue.code, issue.message) for issue in found)
    return [Issue(code=code, severity=severity, message=message) for code, message in unique]
