"""`decide()`: which events change a released plan, worked by hand from the settings."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from twinflow.flow.reschedule import (
    Event,
    LateOutside,
    MachineDown,
    Periodic,
    Rush,
    Scrap,
    decide,
)

DOWN = MachineDown(machine="PRESS-1", minutes=45)
RUSH = Rush(order="WO-9")
SCRAP = Scrap(order="WO-2", percent=8)
OUTSIDE = LateOutside(order="WO-3", hours=5)
PERIODIC = Periodic(hours_since_last_plan=24)


def _policy(**reschedule: Any) -> dict[str, Any]:
    return {"id": "shop", "version": 1, "reschedule": reschedule}


@pytest.mark.parametrize(
    ("event", "action"),
    [(DOWN, "replan"), (RUSH, "insert"), (SCRAP, "replan"), (OUTSIDE, "replan")],
)
def test_the_default_policy_acts_on_every_event(event: Event, action: str) -> None:
    assert decide([event]).action == action


@pytest.mark.parametrize(
    ("event", "setting"),
    [
        (DOWN, "on_machine_down"),
        (RUSH, "on_rush"),
        (SCRAP, "on_scrap"),
        (OUTSIDE, "on_late_outside"),
        (PERIODIC, "on_periodic"),
    ],
)
def test_each_event_has_its_own_ignore_switch(event: Event, setting: str) -> None:
    decision = decide([event], _policy(**{setting: "ignore"}))
    assert decision.action == "ignore"
    assert f"reschedule.{setting} = ignore" in decision.reason


@pytest.mark.parametrize(
    ("event", "setting", "at", "above"),
    [
        (DOWN, "min_down_minutes", 45, 46),
        (SCRAP, "min_scrap_percent", 8, 8.5),
        (OUTSIDE, "min_outside_late_hours", 5, 5.5),
        (PERIODIC, "every_hours", 24, 25),
    ],
)
def test_an_event_acts_at_its_limit_and_not_under_it(
    event: Event, setting: str, at: float, above: float
) -> None:
    assert decide([event], _policy(**{setting: at})).action == "replan"
    under = decide([event], _policy(**{setting: above}))
    assert under.action == "ignore"
    assert f"reschedule.{setting} = {above:g}" in under.reason


def test_the_reason_reads_as_a_sentence_with_the_numbers() -> None:
    assert decide([DOWN], _policy(min_down_minutes=30)).reason == (
        "PRESS-1 is down 45 minutes, which reaches reschedule.min_down_minutes = 30, "
        "and reschedule.on_machine_down = replan."
    )
    assert decide([DOWN], _policy(min_down_minutes=60)).reason == (
        "PRESS-1 is down 45 minutes, under reschedule.min_down_minutes = 60, so it is ignored."
    )
    assert decide([RUSH]).reason == "WO-9 is a rush order, and reschedule.on_rush = insert."


def test_a_rush_and_a_machine_down_are_one_replan() -> None:
    decision = decide([RUSH, DOWN])
    assert decision.action == "replan"
    assert decision.reason.endswith("One replan covers all of these events.")


def test_a_rush_beside_an_event_under_its_limit_is_still_an_insert() -> None:
    decision = decide([RUSH, DOWN], _policy(min_down_minutes=60))
    assert decision.action == "insert"
    assert "reschedule.min_down_minutes = 60" in decision.reason


def test_two_rushes_are_one_insert() -> None:
    assert decide([RUSH, Rush(order="WO-10")]).action == "insert"


def test_a_rush_may_ask_for_a_replan() -> None:
    assert decide([RUSH], _policy(on_rush="replan")).action == "replan"


def test_no_events_change_nothing() -> None:
    decision = decide([])
    assert (decision.action, decision.reason) == ("ignore", "There are no events.")


def test_events_are_typed_and_not_negative() -> None:
    with pytest.raises(ValidationError):
        MachineDown(machine="PRESS-1", minutes=-1)
