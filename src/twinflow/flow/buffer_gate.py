"""The `flow_control` settings as the engine reads them, and the release gate of a plan."""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Mapping

from twinflow.erp.flow_jobs import flow_orders
from twinflow.erp.profile import ErpPolicy
from twinflow.erp.release_gate import DrumStarts, drum_starts, hold_until, release_gate
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import Evidence, Issue, Severity, far_due_issue
from twinflow.flow.compile import SECONDS_PER_HOUR
from twinflow.flow.policy import MAX_BUFFER_RATIO, SchedulingPolicy
from twinflow.scheduling import BufferSettings, KnownDelay, SolveRequest, jobs_with_kept_starts

UNRELEASED = ("planned",)
RATIO_MISSING = (
    "the order has no buffer ratio; set flow_control.buffer_ratio, or fixed hours in "
    "flow_control.shipping_buffer_hours, on the policy"
)


def buffer_settings(policy: SchedulingPolicy) -> BufferSettings:
    settings = policy.flow_control
    hours = settings.shipping_buffer_hours
    drum_hours = settings.constraint_buffer_hours if policy.rope_drum is not None else None
    return BufferSettings(
        ratio=settings.buffer_ratio,
        shipping_buffer_seconds=None if hours is None else hours * SECONDS_PER_HOUR,
        constraint_buffer_seconds=None if drum_hours is None else drum_hours * SECONDS_PER_HOUR,
        whole_seconds=policy.horizon.whole_seconds,
    )


def ratio_inputs(buffer_ratios: Mapping[str, float] | None) -> dict[str, dict[str, float]]:
    """The part of a run id that the orders' own ratios make: nothing without them."""
    return {} if buffer_ratios is None else {"buffer_ratios": dict(buffer_ratios)}


def invalid_ratios(buffer_ratios: Mapping[str, float] | None) -> list[Issue]:
    """The own ratios outside the limits of `flow_control.buffer_ratio`."""
    message = f"the buffer ratio of an order must be above 0 and at most {MAX_BUFFER_RATIO}"
    return [
        Issue(code="buffer_ratio_invalid", severity="hard", message=message, record=order)
        for order, ratio in sorted((buffer_ratios or {}).items())
        if not (math.isfinite(ratio) and 0 < ratio <= MAX_BUFFER_RATIO)
    ]


def missing_ratios(orders: Iterable[str], severity: Severity) -> list[Issue]:
    return [
        Issue(code="buffer_ratio_missing", severity=severity, message=RATIO_MISSING, record=order)
        for order in orders
    ]


def planned_drum_starts(evidence: Evidence, drum: str) -> DrumStarts:
    """When each order is at the drum in a plan. UnknownDrum when the shop does not have it."""
    return drum_starts(evidence.compiled, evidence.schedule, drum)


def with_release_gate(
    snapshot: ErpSnapshot,
    policy: SchedulingPolicy,
    erp: ErpPolicy,
    request: SolveRequest,
    delays: tuple[KnownDelay, ...],
    buffer_ratios: Mapping[str, float] | None,
    rushes: Collection[str],
    starts: DrumStarts,
) -> tuple[SolveRequest, tuple[KnownDelay, ...], list[Issue]]:
    """The request under the release rule, its delays, and the orders planned without the gate.

    `request` already holds the overrides and the previous plan: an order with a step that
    they keep in place has started, and like those in `rushes` it is never held.
    `starts` are the drum steps that the rope counts back from; empty under `buffer_gate`.
    """
    orders = flow_orders(snapshot, erp, request.problem, buffer_ratios or {}, UNRELEASED)
    free = jobs_with_kept_starts(request) | frozenset(rushes)
    gate = release_gate(orders, buffer_settings(policy), free, starts)
    held, explained = hold_until(request, delays, orders, gate.dates, erp)
    issues = [
        *missing_ratios(gate.without_ratio, "soft"),
        *(far_due_issue(due, "soft") for due in gate.far),
    ]
    return held, explained, issues
