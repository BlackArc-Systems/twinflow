"""`release()`, `buffer_status()` and `dispatch_list()`: what may start, what is at risk, what next.

All three read the buffer of each order. The rule and the numbers come from `flow_control` in
the policy; the dates, shares and ranks come from `twinflow.scheduling`.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from twinflow.erp.build import build_problem_from_erp
from twinflow.erp.flow_jobs import FlowOrder, center_steps, flow_orders, waiting_orders
from twinflow.erp.profile import ErpPolicy
from twinflow.erp.release_gate import DrumStarts
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import (
    PLACES,
    SECONDS_PER_HOUR,
    Issue,
    PlanAnswer,
    PlantClock,
    Source,
    erp_issues,
    far_due_issue,
    number_text,
    quotient_text,
    source_for,
)
from twinflow.flow.buffer_gate import (
    buffer_settings,
    invalid_ratios,
    missing_ratios,
    planned_drum_starts,
    ratio_inputs,
)
from twinflow.flow.compile import to_profile
from twinflow.flow.plan import PolicyInput, run_job, unknown_drum_issue
from twinflow.flow.policy import SchedulingPolicy, resolve
from twinflow.scheduling import (
    BufferSettings,
    BufferStatus,
    DispatchRow,
    FlowJob,
    Override,
    ReleaseReason,
    ReleaseRow,
    UnknownDrum,
    Zone,
    dispatch_rows,
    release_rows,
    rope_settings,
    worst_first,
)

SECONDS_PER_DAY = 86_400
WAITING = ("planned", "on_hold")
ON_THE_FLOOR = ("released", "in_process")
Status = Literal["answered", "refused"]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ReleaseLine(_Record):
    """One order. `item` and `ready_on` are set only when material blocks it."""

    order: str
    release_by: str | None
    reason: ReleaseReason
    item: str | None
    ready_on: str | None


class ReleaseAnswer(_Record):
    status: Status
    release: tuple[ReleaseLine, ...] = ()
    hold: tuple[ReleaseLine, ...] = ()
    blocked: tuple[ReleaseLine, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


class BufferLine(_Record):
    """The buffer of one order. `buffer_used` is a share: over 1 when the order is late."""

    order: str
    buffer: Literal["shipping"] = "shipping"
    zone: Zone
    buffer_used: str
    buffer_hours: str
    hours_to_due: str


class BufferStatusAnswer(_Record):
    status: Status
    rows: tuple[BufferLine, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


class DispatchLine(_Record):
    """One step to run. `threat_level` is None with no buffer left, or without a due date."""

    rank: int
    order: str
    step: str
    zone: Zone | None
    buffer_used: str | None
    threat_level: str | None
    next_center: str | None
    pinned: bool
    material: Literal["material_late", "material_short"] | None
    ready_on: str | None


class DispatchAnswer(_Record):
    status: Status
    rows: tuple[DispatchLine, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


@dataclass(frozen=True)
class _Floor:
    """What every answer here starts from. With hard issues there are no `orders`."""

    erp: ErpPolicy
    settings: BufferSettings
    orders: tuple[FlowOrder, ...]
    issues: tuple[Issue, ...]
    refused: bool
    source: Source


def release(
    snapshot: ErpSnapshot,
    policy: PolicyInput = "default",
    *,
    horizon_days: float | None = None,
    buffer_ratios: Mapping[str, float] | None = None,
    previous_plan: PlanAnswer | None = None,
    overrides: Sequence[Override] = (),
    k_table: BaseModel | None = None,
    seed: int = 0,
) -> ReleaseAnswer:
    """Which waiting orders may start now, which must wait, and which lack material.

    `horizon_days` leaves out the orders that only wait for a later release date.
    The rope needs a plan to count back from, so it makes the one that `plan` starts with. Only
    then `previous_plan`, `overrides`, `k_table` and `seed` count: give those of the plan.
    """
    chosen = resolve(policy)
    method = f"release/{chosen.flow_control.release_rule}"
    asked: dict[str, Any] = {"horizon_days": horizon_days}
    first: PlanAnswer | None = None
    if chosen.rope_drum is not None:
        first = run_job(
            snapshot,
            chosen,
            "daily",
            previous=previous_plan,
            overrides=overrides,
            k_table=k_table,
            seed=seed,
            buffer_ratios=buffer_ratios,
            gated=False,
        )
        asked["plan"] = first.source.run_id
    floor = _floor(snapshot, chosen, method, asked, buffer_ratios, WAITING)

    def refused(issues: Iterable[Issue]) -> ReleaseAnswer:
        return ReleaseAnswer(status="refused", issues=tuple(issues), source=floor.source)

    if horizon_days is not None and not horizon_days >= 0:
        message = "horizon_days must be 0 or more"
        return refused([Issue(code="horizon_days_invalid", severity="hard", message=message)])
    if floor.refused:
        return refused(floor.issues)
    starts: DrumStarts = {}
    if first is not None and chosen.rope_drum is not None:
        if first.evidence is None:
            return refused(first.issues)
        try:
            starts = planned_drum_starts(first.evidence, chosen.rope_drum)
        except UnknownDrum as unknown:
            return refused([unknown_drum_issue(unknown)])
    gate = chosen.gates_release
    # Under the gate a rush order goes at once, so it needs no buffer.
    dated = [order for order in floor.orders if not (gate and order.head.order.rush)]
    # The rope's own buffer serves every order here, but no other answer.
    missing = _without_buffer(dated, rope_settings(floor.settings, at_drum=False))
    if missing:
        return refused(missing)
    rows = release_rows(
        waiting_orders(snapshot, floor.erp, floor.orders, starts),
        floor.settings,
        gate=gate,
        until=math.inf if horizon_days is None else horizon_days * SECONDS_PER_DAY,
    )
    clock = PlantClock.of(snapshot)
    lines = {
        name: tuple(_release_line(row, clock) for row in rows if row.listed == name)
        for name in ("release", "hold", "blocked")
    }
    issues = (*floor.issues, *_far_issues(floor.orders))
    return ReleaseAnswer(status="answered", **lines, issues=issues, source=floor.source)


def buffer_status(
    snapshot: ErpSnapshot,
    policy: PolicyInput = "default",
    *,
    orders: Sequence[str] | None = None,
    buffer_ratios: Mapping[str, float] | None = None,
) -> BufferStatusAnswer:
    """How much of its buffer each order on the floor has used, worst first.

    `orders` limits the answer to those orders. One without a due date has no row.
    """
    asked = {"orders": None if orders is None else list(orders)}
    floor = _floor(snapshot, resolve(policy), "buffer_status", asked, buffer_ratios, ON_THE_FLOOR)

    def refused(issues: Iterable[Issue]) -> BufferStatusAnswer:
        return BufferStatusAnswer(status="refused", issues=tuple(issues), source=floor.source)

    if floor.refused:
        return refused(floor.issues)
    known = {order.id for order in snapshot.production_orders}
    unknown = [number for number in dict.fromkeys(orders or ()) if number not in known]
    if unknown:
        return refused(
            _hard("order_not_found", f"there is no order {number}", number) for number in unknown
        )
    chosen = [order for order in floor.orders if orders is None or order.job.job_id in orders]
    missing = _without_buffer(chosen, floor.settings)
    if missing:
        return refused(missing)
    return BufferStatusAnswer(
        status="answered",
        rows=tuple(
            _buffer_line(job, status)
            for job, status in worst_first([order.job for order in chosen], floor.settings)
        ),
        issues=(*floor.issues, *_far_issues(chosen)),
        source=floor.source,
    )


def dispatch_list(
    snapshot: ErpSnapshot,
    center: str,
    policy: PolicyInput = "default",
    *,
    top_n: int | None = None,
    buffer_ratios: Mapping[str, float] | None = None,
) -> DispatchAnswer:
    """What to run next at `center`, the order most at risk first. `top_n` keeps the first rows."""
    asked = {"center": center, "top_n": top_n}
    floor = _floor(snapshot, resolve(policy), "dispatch_list", asked, buffer_ratios, ON_THE_FLOOR)

    def refused(*issues: Issue) -> DispatchAnswer:
        return DispatchAnswer(status="refused", issues=issues, source=floor.source)

    if top_n is not None and top_n < 1:
        message = "top_n must be 1 or more"
        return refused(Issue(code="top_n_invalid", severity="hard", message=message))
    if floor.refused:
        return refused(*floor.issues)
    if center not in {known.id for known in snapshot.work_centers}:
        return refused(_hard("center_not_found", f"there is no work center {center}", center))
    missing = _without_buffer(floor.orders, floor.settings)
    if missing:
        return refused(*missing)
    found = center_steps(snapshot, floor.erp, floor.orders, center)
    rows = dispatch_rows([step for _, step in found], floor.settings)
    clock = PlantClock.of(snapshot)
    listed = {order.job.job_id: order for order, _ in found}
    return DispatchAnswer(
        status="answered",
        rows=tuple(_dispatch_line(rank, row, clock) for rank, row in enumerate(rows, 1))[:top_n],
        issues=(*floor.issues, *_far_issues(listed.values())),
        source=floor.source,
    )


def _floor(
    snapshot: ErpSnapshot,
    policy: SchedulingPolicy,
    method: str,
    asked: Mapping[str, Any],
    buffer_ratios: Mapping[str, float] | None,
    statuses: Collection[str],
) -> _Floor:
    """The orders with one of `statuses`, or the issues that prevent an answer."""
    profile = to_profile(policy)
    build = build_problem_from_erp(snapshot, profile)
    inputs = {"snapshot": build.snapshot_digest, **asked, **ratio_inputs(buffer_ratios)}
    invalid = invalid_ratios(buffer_ratios)
    orders: tuple[FlowOrder, ...] = ()
    if build.request is not None and not invalid:
        problem = build.request.problem
        orders = flow_orders(snapshot, profile.erp, problem, buffer_ratios or {}, statuses)
    return _Floor(
        erp=profile.erp,
        settings=buffer_settings(policy),
        orders=orders,
        issues=tuple(invalid or erp_issues(build.issues)),
        refused=bool(invalid) or build.request is None,
        source=source_for(snapshot, policy, method, inputs),
    )


def _without_buffer(orders: Iterable[FlowOrder], settings: BufferSettings) -> tuple[Issue, ...]:
    """One refusal for each order that has no ratio, when the policy has no buffer either."""
    if settings.ratio is not None or settings.shipping_buffer_seconds is not None:
        return ()
    without = [order.job.job_id for order in orders if order.job.buffer_ratio is None]
    return tuple(missing_ratios(without, "hard"))


def _far_issues(orders: Iterable[FlowOrder]) -> list[Issue]:
    return [far_due_issue(order.far, "soft") for order in orders if order.far is not None]


def _release_line(row: ReleaseRow, clock: PlantClock) -> ReleaseLine:
    return ReleaseLine(
        order=row.order,
        release_by=_moment(row.release_by, clock),
        reason=row.reason,
        item=row.item,
        ready_on=_moment(row.ready_on, clock),
    )


def _buffer_line(job: FlowJob, status: BufferStatus) -> BufferLine:
    return BufferLine(
        order=job.job_id,
        zone=status.zone,
        buffer_used=number_text(status.used),
        buffer_hours=_hours(status.buffer_seconds),
        hours_to_due=_hours(status.seconds_to_due),
    )


def _dispatch_line(rank: int, row: DispatchRow, clock: PlantClock) -> DispatchLine:
    work, status, missing = row.work, row.status, row.missing
    level = None if status is None or status.threat_level == math.inf else status.threat_level
    return DispatchLine(
        rank=rank,
        order=work.job.job_id,
        step=work.step,
        zone=None if status is None else status.zone,
        buffer_used=None if status is None else number_text(status.used),
        threat_level=None if level is None else number_text(level),
        next_center=work.next_center,
        pinned=work.running,
        material=None if missing is None else missing.reason,
        ready_on=None if missing is None else _moment(missing.ready, clock),
    )


def _hours(seconds: float) -> str:
    return quotient_text(seconds, SECONDS_PER_HOUR, PLACES)


def _moment(seconds: float | None, clock: PlantClock) -> str | None:
    return None if seconds is None else clock.text(seconds)


def _hard(code: str, message: str, record: str) -> Issue:
    return Issue(code=code, severity="hard", message=message, record=record)
