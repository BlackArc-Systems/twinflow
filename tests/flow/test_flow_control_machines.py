"""Which machine gives a step its time and its hours when a center has several.

The fastest active machine of the step's own center, with the calendar of that machine. On a tie
it is the lowest machine id. `AS_OF` is Monday 2026-10-05 at noon; the order is due in 60 h.
"""

from __future__ import annotations

from importlib import import_module

import pytest
from _flow_shop import Data, daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot

POLICY = {
    "id": "shop",
    "version": 1,
    "flow_control": {"release_rule": "buffer_gate", "buffer_ratio": 1.0},
}
DUE = "2026-10-07"
AT_40_H = "2026-10-07T04:00:00+00:00"


def _shop(route: Data, machines: dict[str, Data], *, status: str = "planned") -> ErpSnapshot:
    """Every machine is at PRESS but CUT-1. `machines` gives what differs from the default."""
    centers = {name: "CUT" if name == "CUT-1" else "PRESS" for name in machines}
    calendar = daily_hours(8, 16)
    shop = snapshot(
        order("WO-1", DUE, route, status=status), machines=centers, calendars=[calendar]
    )
    changed = tuple(m.model_copy(update=machines[m.id]) for m in shop.machines)
    return shop.model_copy(update={"machines": changed})


def _release_date(route: Data, machines: dict[str, Data]) -> str:
    release = import_module("twinflow.flow.release").release
    (row,) = release(_shop(route, machines), POLICY).hold
    return row.release_by


@pytest.mark.parametrize(
    "machines",
    [
        {"PRESS-1": {"efficiency": 0.5}, "PRESS-2": {}},
        {"PRESS-1": {}, "PRESS-2": {"efficiency": 0.5}},
        # A machine that is not active does not count, as fast as it may be
        {"PRESS-1": {}, "PRESS-2": {"efficiency": 2.0, "active": False}},
    ],
)
def test_the_fastest_active_machine_gives_the_work_time(machines: dict[str, Data]) -> None:
    # 10 h of work: 60 - 20 = 40 h. At half speed it is 20 h, at double speed 50 h
    assert _release_date(step("10", 10), machines) == AT_40_H


def test_buffer_status_counts_the_fastest_machine_too() -> None:
    machines = {"PRESS-1": {"efficiency": 0.5}, "PRESS-2": {}}
    shop = _shop(step("10", 10), machines, status="released")
    (row,) = import_module("twinflow.flow.release").buffer_status(shop, POLICY).rows
    # 60 - 10 = 50 h to spare of 10 h: 1 - 5
    assert (row.buffer_hours, row.buffer_used) == ("10.000", "-4.000")


@pytest.mark.parametrize(
    ("slow", "fast", "release_by"),
    [
        # 4 h of work and 4 h of buffer. In shifts (08-16) they fill Wednesday
        ({}, {"calendar_id": "DAILY"}, "2026-10-07T08:00:00+00:00"),
        # Always open: 60 - 8 = 52 h
        ({"calendar_id": "DAILY"}, {}, "2026-10-07T16:00:00+00:00"),
    ],
)
def test_the_hours_are_those_of_the_fastest_machine(
    slow: Data, fast: Data, release_by: str
) -> None:
    machines = {"PRESS-1": {**slow, "efficiency": 0.5}, "PRESS-2": fast}
    assert _release_date(step("10", 4), machines) == release_by


@pytest.mark.parametrize("listed", [("PRESS-1", "PRESS-2"), ("PRESS-2", "PRESS-1")])
@pytest.mark.parametrize(
    ("in_shifts", "release_by"),
    [("PRESS-1", "2026-10-07T08:00:00+00:00"), ("PRESS-2", "2026-10-07T16:00:00+00:00")],
)
def test_of_two_equal_machines_the_lowest_id_counts(
    listed: tuple[str, str], in_shifts: str, release_by: str
) -> None:
    """PRESS-1 counts, in shifts or always open, in whatever order the machines are listed."""
    machines = {name: {"calendar_id": "DAILY"} if name == in_shifts else {} for name in listed}
    assert _release_date(step("10", 4), machines) == release_by


@pytest.mark.parametrize("preferred", ["PRESS", "CUT"])
def test_a_faster_machine_of_another_center_does_not_count(preferred: str) -> None:
    route = step("10", 10)
    (own,) = route["options"]
    route["options"] = [
        {**own, "work_center_id": center, "preference": int(center != preferred)}
        for center in ("PRESS", "CUT")
    ]
    assert _release_date(route, {"PRESS-1": {}, "CUT-1": {"efficiency": 2.0}}) == AT_40_H
