"""A snapshot with one thing changed, for a what-if. The snapshot given is never touched."""

from __future__ import annotations

import datetime as dt

from twinflow.erp.schema import ErpSnapshot, Overtime, OvertimeException, OvertimeWindow

__all__ = ["with_overtime_shift", "without_order"]

NO_OVERTIME = Overtime(week=(), exceptions=())


def without_order(snapshot: ErpSnapshot, order: str) -> ErpSnapshot:
    """The shop as if `order` had never come in: its material is free for the others too."""
    others = tuple(known for known in snapshot.production_orders if known.id != order)
    return snapshot.model_copy(update={"production_orders": others, "digest": None})


def with_overtime_shift(
    snapshot: ErpSnapshot, center: str, day: dt.date, window: OvertimeWindow
) -> ErpSnapshot:
    """`window` as overtime on `day` at every machine of `center`, besides what is there."""
    centers = tuple(
        known.model_copy(update={"overtime": _added(known.overtime or NO_OVERTIME, day, window)})
        if known.id == center
        else known
        for known in snapshot.work_centers
    )
    # A machine's own overtime replaces its center's, so it needs the shift as well.
    machines = tuple(
        machine.model_copy(update={"overtime": _added(machine.overtime, day, window)})
        if machine.work_center_id == center and machine.overtime is not None
        else machine
        for machine in snapshot.machines
    )
    return snapshot.model_copy(
        update={"work_centers": centers, "machines": machines, "digest": None}
    )


def _added(overtime: Overtime, day: dt.date, window: OvertimeWindow) -> Overtime:
    """An exception date replaces its weekday's windows, so it has to repeat them."""
    dated = {found.date: found.windows for found in overtime.exceptions}
    weekly = {found.weekday: found.windows for found in overtime.week}
    dated[day] = (*dated.get(day, weekly.get(day.weekday(), ())), window)
    return Overtime(
        week=overtime.week,
        exceptions=tuple(
            OvertimeException(date=date, windows=windows) for date, windows in dated.items()
        ),
    )
