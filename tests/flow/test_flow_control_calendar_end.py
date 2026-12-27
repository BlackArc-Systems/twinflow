"""Orders due after the calendars end: named, not dated, and never guessed.

Calendars run 4 x `horizon.days`, or `horizon.days` with `horizon.hard`. Most tests plan 1 day,
so they end 96 h after `AS_OF` (Monday 2026-10-05, noon): Friday 2026-10-09 at noon. The press
is open 08-16.
"""

from __future__ import annotations

import re
from importlib import import_module
from typing import Any

import pytest
from _flow_shop import AS_OF, Data, daily_hours, order, snapshot, step

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.plan import plan

CODE = "due_after_calendar"
FAR = "2026-10-12"
QUESTIONS = ("release", "buffer_status", "dispatch_list", "plan")


def _policy(
    days: int = 1, *, hard: bool = False, ratio: float = 1.0, loading: str = "forward"
) -> dict[str, Any]:
    return {
        "id": "shop",
        "version": 1,
        "solvers": {"daily": ["edd"]},
        "horizon": {"days": days, "hard": hard},
        "flow_control": {
            "release_rule": "buffer_gate",
            "buffer_ratio": ratio,
            "loading": loading,
        },
    }


def _shop(due: str, *steps: Data, status: str = "planned", **extra: Any) -> ErpSnapshot:
    route = steps or (step("10", 4),)
    items = [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]
    waiting = order("WO-1", due, *route, status=status, **extra)
    return snapshot(waiting, calendar=daily_hours(8, 16), items=items)


def _ask(question: str, due: str, policy: Any) -> Any:
    """`release` and `plan` read an unreleased order, the other two a released one."""
    if question == "plan":
        return plan(_shop(due), policy)
    asked = getattr(import_module("twinflow.flow.release"), question)
    if question == "release":
        return asked(_shop(due), policy)
    shop = _shop(due, status="released")
    return asked(shop, "PRESS", policy) if question == "dispatch_list" else asked(shop, policy)


def _named(answer: Any) -> list[tuple[str | None, str]]:
    return [(issue.record, issue.severity) for issue in answer.issues if issue.code == CODE]


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize(
    ("due", "named"),
    [("2026-10-08", []), ("2026-10-09", [("WO-1", "soft")])],  # 84 h and 108 h
)
def test_every_answer_names_an_order_due_after_the_calendars_end(
    question: str, due: str, named: list[tuple[str, str]]
) -> None:
    answer = _ask(question, due, _policy())
    assert answer.status in ("answered", "planned"), answer.issues
    assert _named(answer) == named


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize(
    ("due", "hard", "days"),
    [
        # The end of 10-12 is 7.5 days from now, the end of 11-30 is 56.5 days
        (FAR, False, 2),
        (FAR, True, 8),
        ("2026-11-30", False, 15),
        ("2026-11-30", True, 57),
        # The last days inside the limit: 729.5 and 365.5 days
        ("2028-10-03", False, 183),
        ("2027-10-05", True, 366),
    ],
)
def test_the_issue_says_which_horizon_reaches_the_due_date(
    question: str, due: str, hard: bool, days: int
) -> None:
    answer = _ask(question, due, _policy(hard=hard))
    (message,) = [issue.message for issue in answer.issues if issue.code == CODE]
    assert "horizon.days" in message
    assert re.search(rf"\b{days}\b", message), message
    # It is the lowest number that does
    assert _named(_ask(question, due, _policy(days, hard=hard))) == []
    assert _named(_ask(question, due, _policy(days - 1, hard=hard))) == [("WO-1", "soft")]


@pytest.mark.parametrize("question", QUESTIONS)
@pytest.mark.parametrize(
    ("due", "hard", "limit"),
    [
        # One day later than the last days inside: no horizon.days reaches them
        ("2028-10-04", False, 730),
        ("2036-01-09", False, 730),
        ("2027-10-06", True, 366),  # the highest horizon.days
    ],
)
def test_past_the_limit_the_issue_names_the_limit_and_no_setting(
    question: str, due: str, hard: bool, limit: int
) -> None:
    answer = _ask(question, due, _policy(hard=hard))
    assert _named(answer) == [("WO-1", "soft")]
    (message,) = [issue.message for issue in answer.issues if issue.code == CODE]
    assert f"{limit} day limit" in message
    assert "horizon" not in message


@pytest.mark.parametrize("due", [FAR, "2036-01-09"])
def test_the_order_is_held_with_a_blank_release_date(due: str) -> None:
    answer = _ask("release", due, _policy())
    assert (answer.release, answer.blocked) == ((), ())
    assert [(r.order, r.release_by, r.reason) for r in answer.hold] == [("WO-1", None, CODE)]


def test_an_order_inside_the_calendars_keeps_its_date() -> None:
    # Due at the end of Thursday: 4 h of work and 4 h of buffer fill it
    (row,) = _ask("release", "2026-10-08", _policy()).hold
    assert (row.release_by, row.reason) == ("2026-10-08T08:00:00+00:00", "before_release_date")


@pytest.mark.parametrize(
    ("promised", "listed", "reason", "item"),
    [
        (None, "blocked", "material_short", "steel"),
        ("2026-10-08", "hold", CODE, None),  # there is no date that it could miss
    ],
)
def test_only_a_shortage_blocks_it(
    promised: str | None, listed: str, reason: str, item: str | None
) -> None:
    need = {
        "item_id": "steel",
        "qty_required": 5.0,
        "qty_issued": 0.0,
        "lineage": {"table": "Material", "key": ["steel"]},
    }
    bought = {
        "order_type": "PO",
        "order_nbr": "PO-7",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "qty_ordered": 5.0,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": promised,
        "receipts": [],
        "lineage": {"table": "Purchase", "key": ["PO-7", "1"]},
    }
    shop = _shop(FAR, materials=[need])
    if promised:
        lines = snapshot(purchase_lines=[bought]).purchase_lines
        shop = shop.model_copy(update={"purchase_lines": lines})
    answer = import_module("twinflow.flow.release").release(shop, _policy())
    assert len(answer.release + answer.hold + answer.blocked) == 1
    (row,) = getattr(answer, listed)
    assert (row.release_by, row.reason, row.item) == (None, reason, item)


def test_a_gated_plan_plans_it_without_the_gate() -> None:
    answer = _ask("plan", FAR, _policy())
    assert [(row.order, row.start) for row in answer.rows] == [("WO-1", AS_OF)]


def test_a_backward_plan_still_refuses_it() -> None:
    """ "As late as possible" has no answer for it, gate or no gate."""
    answer = _ask("plan", FAR, _policy(loading="backward_then_forward"))
    assert (answer.status, _named(answer)) == ("refused", [("WO-1", "hard")])


@pytest.mark.parametrize(
    ("vendor_hours", "used"),
    [
        # Open to Friday noon: 4 + 8 + 8 + 8 + 4 = 32 h. The buffer is 8 x 4 = 32 h
        (0, "0.125"),  # 32 - 4 = 28 h to spare
        (24, "0.375"),  # work ends by Thursday noon: 24 - 4 = 20 h to spare
    ],
)
def test_buffer_status_counts_only_to_the_end_of_the_calendars(
    vendor_hours: float, used: str
) -> None:
    outside = {"vendor_id": "V-1", "lead_seconds": vendor_hours * 3600.0}
    coating = step("20", 0, options=[], outside=outside)
    route = (step("10", 4), coating) if vendor_hours else (step("10", 4),)
    shop = _shop(FAR, *route, status="released")
    answer = import_module("twinflow.flow.release").buffer_status(shop, _policy(ratio=8.0))
    rows = [(r.order, r.buffer_used, r.buffer_hours, r.hours_to_due) for r in answer.rows]
    assert rows == [("WO-1", used, "32.000", "32.000")]
