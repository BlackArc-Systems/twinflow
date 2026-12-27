"""`sequence()`: the queue of one work center, in the order a rule says to run it."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from twinflow.erp.build import build_problem_from_erp
from twinflow.erp.center_queue import QUEUE_RULES, QueuedStep, WaitingStep, center_queue
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import (
    SECONDS_PER_HOUR,
    Issue,
    PlantClock,
    Source,
    erp_issues,
    quotient_text,
    source_for,
)
from twinflow.flow.compile import to_profile
from twinflow.flow.plan import PolicyInput
from twinflow.flow.policy import resolve

PLACES = Decimal("0.0001")
CRITICAL_RATIO = "critical_ratio"
FIFO = "fifo"


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SequenceRow(_Record):
    """One step that can start now. `critical_ratio` is set only for that rule."""

    order: str
    step: str
    due: str | None
    hours: str
    critical_ratio: str | None


class NotReady(_Record):
    """One open step of the center that cannot start now, and why."""

    order: str
    step: str
    reason: str


class SequenceAnswer(_Record):
    status: Literal["listed", "refused"]
    rows: tuple[SequenceRow, ...] = ()
    not_ready: tuple[NotReady, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


def sequence(
    snapshot: ErpSnapshot,
    center: str,
    rule: str = "edd",
    policy: PolicyInput = "default",
) -> SequenceAnswer:
    """What runs next at `center`. The rule is the one named here, not the policy's solvers."""
    chosen = resolve(policy)
    profile = to_profile(chosen)
    build = build_problem_from_erp(snapshot, profile)
    inputs = {"snapshot": build.snapshot_digest, "center": center, "rule": rule}
    source = source_for(snapshot, chosen, f"sequence/{rule}", inputs)

    def refused(*issues: Issue) -> SequenceAnswer:
        return SequenceAnswer(status="refused", issues=issues, source=source)

    if rule not in QUEUE_RULES:
        known = ", ".join(QUEUE_RULES)
        return refused(_hard("unknown_rule", f"unknown rule {rule!r}; known: {known}", rule))
    if build.request is None:
        return refused(*erp_issues(build.issues))
    if center not in {known.id for known in snapshot.work_centers}:
        return refused(_hard("unknown_work_center", f"there is no work center {center}", center))
    queue = center_queue(snapshot, profile.erp, build.request.problem, center, rule)
    if rule == FIFO:
        undated = dict.fromkeys(step.order for step in queue.ready if step.release_day is None)
        if undated:
            message = "the order has no release date, and fifo orders work by it"
            return refused(*(_hard("no_release_date", message, order) for order in undated))
    clock = PlantClock.of(snapshot)
    return SequenceAnswer(
        status="listed",
        rows=tuple(_row(step, rule) for step in queue.ready),
        not_ready=tuple(
            NotReady(order=step.order, step=step.step, reason=_reason(step, clock))
            for step in queue.waiting
        ),
        issues=tuple(erp_issues(build.issues)),
        source=source,
    )


def _row(step: QueuedStep, rule: str) -> SequenceRow:
    ratio = None
    if rule == CRITICAL_RATIO and step.due is not None and step.work_left:
        ratio = quotient_text(step.due, step.work_left, PLACES)
    return SequenceRow(
        order=step.order,
        step=step.step,
        due=None if step.due_day is None else step.due_day.isoformat(),
        hours=quotient_text(step.seconds, SECONDS_PER_HOUR, PLACES),
        critical_ratio=ratio,
    )


def _reason(step: WaitingStep, clock: PlantClock) -> str:
    if step.cause == "on_hold":
        return "work order is on hold"
    if step.cause == "running":
        return "is running"
    if step.cause == "earlier_steps":
        return f"waits for step {', '.join(step.earlier_steps)}"
    if step.cause == "release_date":
        return f"work order starts {step.release_day}"
    return f"waits for material until {clock.text(step.material_ready or 0.0)}"


def _hard(code: str, message: str, record: str) -> Issue:
    return Issue(code=code, severity="hard", message=message, record=record)
