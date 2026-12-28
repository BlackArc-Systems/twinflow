"""Which waiting orders may start: release, hold or blocked, with one reason each (COMP-004).

Times are seconds from `as_of`. The first of these that applies decides:

1. the order is on hold;
2. material is not there by the release date (by now, when the order may start now);
3. the date itself. Without a gate every order may start.

An order without a release date (no due date, or due after the calendars end) is held, and only
material that no supply covers blocks it.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from twinflow.scheduling.flow_control.buffers import (
    TIME_TOLERANCE,
    BufferSettings,
    FlowJob,
)
from twinflow.scheduling.flow_control.rope import rope_date
from twinflow.scheduling.kernel.id_order import IdKey, id_key

ReleaseList: TypeAlias = Literal["release", "hold", "blocked"]
ReleaseReason: TypeAlias = Literal[
    "at_order",
    "rush",
    "release_date_reached",
    "release_date_passed",
    "on_hold",
    "no_due_date",
    "due_after_calendar",
    "before_release_date",
    "material_late",
    "material_short",
]
MaterialReason: TypeAlias = Literal["material_late", "material_short"]


@dataclass(frozen=True, slots=True, kw_only=True)
class MissingItem:
    """An item that is not in stock for a need. `ready` None: no supply covers it."""

    item: str
    ready: float | None

    @property
    def reason(self) -> MaterialReason:
        return "material_short" if self.ready is None else "material_late"


@dataclass(frozen=True, slots=True, kw_only=True)
class WaitingOrder:
    """An order that is not released yet.

    `drum_starts` maps its planned drum steps to their starts. With them the rope gives the
    release date, and the due date is not read.
    """

    job: FlowJob
    on_hold: bool
    rush: bool
    due_after_calendar: bool
    missing: tuple[MissingItem, ...]
    drum_starts: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReleaseRow:
    """One order. `item` and `ready_on` are set only when material blocks it."""

    order: str
    listed: ReleaseList
    reason: ReleaseReason
    release_by: float | None
    item: str | None = None
    ready_on: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Opening:
    """What the date alone says. Material that comes after `limit` is late."""

    listed: ReleaseList
    reason: ReleaseReason
    release_by: float | None
    limit: float


def release_rows(
    orders: Iterable[WaitingOrder],
    settings: BufferSettings,
    *,
    gate: bool,
    at: float = 0.0,
    until: float = math.inf,
) -> tuple[ReleaseRow, ...]:
    """Every order by release date, then by order number read as a number.

    `gate` holds each order until its release date. An order whose date is after `until` is
    left out, unless something else than the date stops it. BufferRatioMissing when an order
    that needs a buffer has none; a rush order under the gate needs none.
    """
    rows = [_row(order, settings, gate, at) for order in orders]
    return tuple(sorted((row for row in rows if not _is_later(row, until)), key=_by_date))


def missing_after(missing: Iterable[MissingItem], limit: float) -> MissingItem | None:
    """The item that holds the work longest, of those not there at `limit`.

    One that no supply covers comes first, then the one that arrives last, then the lowest id.
    """
    late = (m for m in missing if m.ready is None or m.ready > limit + TIME_TOLERANCE)
    return min(
        late, key=lambda m: (-math.inf if m.ready is None else -m.ready, m.item), default=None
    )


def _row(order: WaitingOrder, settings: BufferSettings, gate: bool, at: float) -> ReleaseRow:
    opening = _opening(order, settings, gate, at)
    number, release_by = order.job.job_id, opening.release_by
    if order.on_hold:
        return ReleaseRow(order=number, listed="hold", reason="on_hold", release_by=release_by)
    item = missing_after(order.missing, opening.limit)
    if item is not None:
        return ReleaseRow(
            order=number,
            listed="blocked",
            reason=item.reason,
            release_by=release_by,
            item=item.item,
            ready_on=item.ready,
        )
    return ReleaseRow(
        order=number, listed=opening.listed, reason=opening.reason, release_by=release_by
    )


def _opening(order: WaitingOrder, settings: BufferSettings, gate: bool, at: float) -> _Opening:
    if not gate:
        return _Opening(listed="release", reason="at_order", release_by=None, limit=at)
    if order.rush:
        return _Opening(listed="release", reason="rush", release_by=at, limit=at)
    if order.due_after_calendar and not order.drum_starts:
        return _Opening(listed="hold", reason="due_after_calendar", release_by=None, limit=math.inf)
    date = rope_date(order.job, order.drum_starts, settings, at)
    if date is None:
        return _Opening(listed="hold", reason="no_due_date", release_by=None, limit=math.inf)
    if date > at:
        return _Opening(listed="hold", reason="before_release_date", release_by=date, limit=date)
    reason: ReleaseReason = "release_date_reached" if date == at else "release_date_passed"
    return _Opening(listed="release", reason=reason, release_by=at, limit=at)


def _is_later(row: ReleaseRow, until: float) -> bool:
    if row.reason != "before_release_date" or row.release_by is None:
        return False
    return row.release_by > until


def _by_date(row: ReleaseRow) -> tuple[float, IdKey]:
    date = math.inf if row.release_by is None else row.release_by
    return date, id_key(row.order, "number")
