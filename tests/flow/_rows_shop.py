"""Plain shop rows as a `twinflow.erp/1` snapshot, for the sequence and plan tests.

The row builders take the inputs of the retired stage 1 cases (`tests/schedule_service`), so
each case keeps its input and its expected times. Monday 2026-01-05 08:00 is the usual start.
At a quantity of 100, the `run` of a step is simply its run time in minutes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan
from twinflow.scheduling import verify

Row = dict[str, Any]
MONDAY = "2026-01-05T08:00:00"
WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
BACKWARD = "backward_then_forward"
"""The `flow_control.loading` that plans work as late as its due date allows."""
ENGINE_RULES = {"critical_ratio": "cr"}
"""Rule names of `sequence` that the engine spells in another way."""


# --- rows -----------------------------------------------------------------------------------


def center(number: str = "WC-1", **changes: Any) -> Row:
    """One machine, one 8 hour shift from 08:00, open every day, unless changed.

    `windows` replaces the shift with several, as `("08:00", "12:00")` pairs. `efficiencies`
    lists one percentage for each machine and replaces `machines` and `efficiency`.
    """
    base = {"hours": "8", "day_start": "08:00", "machines": 1, "efficiency": "100"}
    return {"number": number, "working_days": WEEK, **base, **changes}


def step(number: str, routing: str, sequence: int, run: str, **changes: Any) -> Row:
    """`outside_hours` makes it a vendor step; `predecessors` and `wait_minutes` are optional."""
    base = {"center": "WC-1", "setup_minutes": "0", "run_minutes_per_100": run}
    return {"number": number, "routing": routing, "sequence": sequence, **base, **changes}


def order(number: str, routing: str, due: str | None, **changes: Any) -> Row:
    """`start` is the release date. `fields` go to the snapshot's order record as they are."""
    return {"number": number, "routing": routing, "due": due, "open_quantity": "100", **changes}


def closed(day: str, hours: str = "0", center_number: str = "WC-1") -> Row:
    """The hours of one date at one center; "0" closes it."""
    return {"center": center_number, "date": day, "hours": hours}


def shop_rows(**changes: Any) -> Row:
    """One center and one 2 hour order, unless changed."""
    return {
        "as_of": MONDAY,
        "timezone": "UTC",
        "work_centers": [center()],
        "routing_steps": [step("RST-1", "RTG-1", 10, "120")],
        "work_orders": [order("WO-1", "RTG-1", "2026-01-09")],
        "capacity_exceptions": [],
        **changes,
    }


def single_step_orders(*specs: tuple[str, str, str | None], **order_changes: Any) -> Row:
    """`(work order, run minutes, due)` per order, each on its own one step routing at WC-1."""
    return {
        "routing_steps": [step(f"RST-{wo}", f"RTG-{wo}", 10, run) for wo, run, _ in specs],
        "work_orders": [order(wo, f"RTG-{wo}", due, **order_changes) for wo, _, due in specs],
    }


# --- rows to snapshot -----------------------------------------------------------------------


def _lineage(table: str, *key: str) -> Row:
    return {"table": table, "key": list(key)}


def _minute(clock: str) -> int:
    hours, minutes = clock.split(":")[:2]
    return int(hours) * 60 + int(minutes)


def _window(start: int, length: int) -> Row:
    """Minutes `[start, start + length)`; past midnight the end is on the next day."""
    end = start + length
    return {"start_minute": start, "end_minute": end if end <= 1440 else end - 1440}


def _windows(row: Row, hours: str | None = None) -> list[Row]:
    if hours is None and "windows" in row:
        return [
            _window(_minute(opens), _minute(closes) - _minute(opens))
            for opens, closes in row["windows"]
        ]
    length = round(float(row["hours"] if hours is None else hours) * 60)
    return [_window(_minute(row["day_start"]), length)] if length else []


def _calendar(row: Row, exceptions: list[Row]) -> Row:
    return {
        "id": row["number"],
        "week": [
            {"weekday": WEEK.index(day), "windows": _windows(row)} for day in row["working_days"]
        ],
        "exceptions": [
            {"date": item["date"], "windows": _windows(row, item["hours"])}
            for item in exceptions
            if item["center"] == row["number"]
        ],
        "lineage": _lineage("Calendar", row["number"]),
    }


def _machines(row: Row) -> list[Row]:
    percents = row.get("efficiencies") or [row["efficiency"]] * int(row["machines"])
    return [
        {
            "id": f"{row['number']}/{n}",
            "work_center_id": row["number"],
            "active": True,
            "efficiency": float(percent) / 100,
            "lineage": _lineage("Machine", row["number"], str(n)),
        }
        for n, percent in enumerate(percents, start=1)
    ]


def _operation(row: Row, wo: Row) -> Row:
    """One order step. New snapshot fields are named only when the row sets them."""
    quantity = float(wo["open_quantity"])
    done, running = (row["number"] in wo.get(key, ()) for key in ("completed_steps", "running"))
    found: Row = {
        "op_id": row["number"],
        "sequence": int(row["sequence"]),
        "work_center_id": row["center"],
        "options": [],
        "setup_params": {},
        "queue_seconds": float(row.get("queue_minutes", 0)) * 60,
        "move_seconds": float(row.get("move_minutes", 0)) * 60,
        "status": "complete" if done else "in_process" if running else "pending",
        "qty_to_produce": quantity,
        "qty_complete": 0.0,
        "qty_scrapped": 0.0,
        "qty_remaining": 0.0 if done else quantity,
        "lineage": _lineage("Step", wo["number"], row["number"]),
    }
    if "outside_hours" in row:
        lead = float(row["outside_hours"]) * 3600
        found["outside"] = {"vendor_id": "V-1", "lead_seconds": lead}
    else:
        found["options"] = [
            {
                "work_center_id": row["center"],
                "setup_seconds": float(row["setup_minutes"]) * 60,
                "run_seconds_per_unit": float(row["run_minutes_per_100"]) * 60 / 100,
                "preference": 0,
                "lineage": _lineage("Option", row["number"]),
            }
        ]
    if "wait_minutes" in row:
        found["wait_seconds"] = float(row["wait_minutes"]) * 60
    if row.get("predecessors") is not None:
        found["predecessors"] = list(row["predecessors"])
    return found


def _order(wo: Row, steps: list[Row]) -> Row:
    own = sorted(
        (row for row in steps if row["routing"] == wo["routing"]), key=lambda row: row["sequence"]
    )
    return {
        "id": wo["number"],
        "order_type": "WO",
        "item_id": "part",
        "quantity": float(wo["open_quantity"]),
        "status": "released",
        "rush": False,
        "hold": False,
        "release_date": wo.get("start"),
        "due_date": wo["due"],
        "sales_links": [],
        "operations": [_operation(row, wo) for row in own],
        "materials": [],
        "lineage": _lineage("Order", wo["number"]),
        **wo.get("fields", {}),
    }


def snapshot_of(rows: Row, **extra: Any) -> ErpSnapshot:
    """The rows as a snapshot; `extra` replaces whole collections."""
    zone = rows["timezone"]
    as_of = datetime.fromisoformat(rows["as_of"])
    offset = "+00:00" if zone == "UTC" else rows["utc_offset"]
    collections = ("boms", "routings", "labor_pools", "sales_order_lines", "customers")
    data: Row = {
        "schema_version": "twinflow.erp/1",
        "as_of": f"{as_of.isoformat()}{offset}",
        "plant_timezone": zone,
        "source": {
            "system": "example-erp",
            "instance": "test",
            "extractor": "hand",
            "extractor_version": "1",
            "generation": None,
        },
        **{name: [] for name in (*collections, "source_issues", "purchase_lines", "inventory")},
        "items": [{"id": "part", "uom": "piece", "attributes": {}, "lineage": _lineage("I", "p")}],
        "vendors": [{"id": "V-1", "lineage": _lineage("Vendor", "V-1")}],
        "work_centers": [
            {
                "id": row["number"],
                "calendar_id": row["number"],
                "attributes": {},
                "lineage": _lineage("Center", row["number"]),
            }
            for row in rows["work_centers"]
        ],
        "machines": [machine for row in rows["work_centers"] for machine in _machines(row)],
        "calendars": [_calendar(row, rows["capacity_exceptions"]) for row in rows["work_centers"]],
        "production_orders": [_order(wo, rows["routing_steps"]) for wo in rows["work_orders"]],
        **extra,
    }
    return ErpSnapshot.model_validate(data)


# --- policies and plans ---------------------------------------------------------------------


def policy(rule: str = "edd", *, backward: bool = False, **sections: Mapping[str, Any]) -> Row:
    """A policy that plans with one rule; `sections` add settings to it.

    Only the settings a case needs are named, so a case that needs none runs on any engine.
    """
    solver = ENGINE_RULES.get(rule, rule)
    solvers: Row = {"daily": [solver]}
    horizon: Row = {}
    if backward:
        horizon = {"look_back_days": 30}
        sections = {"flow_control": {"loading": BACKWARD}, **sections}
    merged = {"solvers": solvers, "horizon": horizon}
    for name, settings in sections.items():
        merged[name] = {**merged.get(name, {}), **settings}
    return {"id": "shop", "version": 1, **merged}


def planned(rows: Row, chosen: Row, **options: Any) -> PlanAnswer:
    """The plan of `rows`, checked by the engine's independent verifier."""
    answer = plan(snapshot_of(rows), chosen, **options)
    assert answer.status == "planned", answer.issues
    assert answer.evidence is not None
    checked = verify(
        answer.evidence.compiled, options.get("overrides", ()), answer.evidence.schedule
    )
    assert checked.valid, checked.issues
    return answer


def forward(rule: str = "edd", **changes: Any) -> PlanAnswer:
    return planned(shop_rows(**changes), policy(rule))


def backward(rule: str = "edd", **changes: Any) -> PlanAnswer:
    return planned(shop_rows(**changes), policy(rule, backward=True))


# --- reading an answer ----------------------------------------------------------------------


def short(text: str) -> str:
    """An ISO time as `MM-DD HH:MM`."""
    return datetime.fromisoformat(text).strftime("%m-%d %H:%M")


def placed(answer: PlanAnswer) -> dict[tuple[str, str], tuple[str, str]]:
    """`(work order, step) -> (start, finish)`."""
    return {(row.order, row.step): (short(row.start), short(row.finish)) for row in answer.rows}


def by_order(answer: PlanAnswer) -> dict[str, tuple[str, str]]:
    """`placed` for plans with one step per order."""
    return {wo: times for (wo, _), times in placed(answer).items()}


def late(answer: PlanAnswer) -> list[str]:
    return [row.order for row in answer.late_orders]


def moved(answer: PlanAnswer) -> list[tuple[str, str | None]]:
    """Each order that backward planning moved forward, with the start it needed."""
    return [(row.order, row.needed_start) for row in answer.moved_forward]
