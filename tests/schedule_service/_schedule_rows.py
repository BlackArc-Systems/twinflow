"""Plain ERP rows for the schedule service tests; Monday 2026-01-05 08:00 is the usual start."""

from __future__ import annotations

from typing import Any

Row = dict[str, Any]
MONDAY = "2026-01-05T08:00:00"


def center(number: str = "WC-1", **changes: Any) -> Row:
    """One machine, one 8 hour shift from 08:00, open every day, unless changed."""
    return {"number": number, "hours_per_shift": "8", "day_start": "08:00:00", **changes}


def step(number: str, routing: str, sequence: str, run: str, **changes: Any) -> Row:
    """At a quantity of 100, `run` is simply the run minutes of the step."""
    base = {"center": "WC-1", "setup_minutes": "0", "run_minutes_per_100": run}
    return {"number": number, "routing": routing, "sequence": sequence, **base, **changes}


def order(number: str, routing: str, due: str, **changes: Any) -> Row:
    return {"number": number, "routing": routing, "due": due, "open_quantity": "100", **changes}


def closed(number: str, day: str, hours: str = "0", center_number: str = "WC-1") -> Row:
    return {"number": number, "center": center_number, "date": day, "hours": hours}


def plan_rows(**changes: Any) -> Row:
    """A plan request with one center and one 2 hour order, unless changed."""
    return {
        "as_of": MONDAY,
        "direction": "forward",
        "rule": "edd",
        "work_centers": [center()],
        "routing_steps": [step("RST-1", "RTG-1", "10", "120")],
        "work_orders": [order("WO-1", "RTG-1", "2026-01-09")],
        **changes,
    }


def single_step_orders(*specs: tuple[str, str, str], **order_changes: Any) -> Row:
    """`(work order, run minutes, due)` per order, each on its own one step routing at WC-1."""
    return {
        "routing_steps": [step(f"RST-{wo}", f"RTG-{wo}", "10", run) for wo, run, _ in specs],
        "work_orders": [order(wo, f"RTG-{wo}", due, **order_changes) for wo, _, due in specs],
    }


def placed(answer: Any) -> dict[tuple[str, str], tuple[str, str]]:
    """`(work order, step) -> (start, finish)` as `MM-DD HH:MM` text."""
    return {
        (row.work_order, row.step): (
            row.planned_start.strftime("%m-%d %H:%M"),
            row.planned_finish.strftime("%m-%d %H:%M"),
        )
        for row in answer.rows
    }


def by_order(answer: Any) -> dict[str, tuple[str, str]]:
    """`placed` for plans with one step per order."""
    return {wo: times for (wo, _), times in placed(answer).items()}
