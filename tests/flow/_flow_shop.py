"""A small shop for the flow tests: press work on one center, times easy to work by hand."""

from __future__ import annotations

from typing import Any

from twinflow.erp.schema import ErpSnapshot
from twinflow.scheduling import ExpediteOverride

AS_OF = "2026-10-05T12:00:00+00:00"
Data = dict[str, Any]


def _lineage(table: str, *key: str) -> Data:
    return {"table": table, "key": list(key)}


def step(
    op_id: str, hours: float, center: str = "PRESS", *, status: str = "pending", **extra: Any
) -> Data:
    """One step of 1 unit; any active machine of `center` can run it."""
    options = [
        {
            "work_center_id": center,
            "setup_seconds": 0.0,
            "run_seconds_per_unit": hours * 3600,
            "preference": 0,
            "lineage": _lineage("Option", op_id),
        }
    ]
    return {
        "op_id": op_id,
        "sequence": int(op_id),
        "work_center_id": center,
        "options": options,
        "setup_params": {},
        "queue_seconds": 0.0,
        "move_seconds": 0.0,
        "status": status,
        "qty_to_produce": 1.0,
        "qty_complete": 0.0,
        "qty_scrapped": 0.0,
        "qty_remaining": 1.0,
        "lineage": _lineage("Step", op_id),
        **extra,
    }


def order(number: str, due: str | None, *steps: Data, **extra: Any) -> Data:
    return {
        "id": number,
        "order_type": "WO",
        "item_id": "bracket",
        "quantity": 1.0,
        "status": "released",
        "rush": False,
        "hold": False,
        "due_date": due,
        "sales_links": [],
        "operations": list(steps),
        "materials": [],
        "lineage": _lineage("Order", number),
        **extra,
    }


def daily_hours(start_hour: int, end_hour: int) -> Data:
    """A calendar open for the same hours every day."""
    window = {"start_minute": start_hour * 60, "end_minute": end_hour * 60}
    return {
        "id": "DAILY",
        "week": [{"weekday": day, "windows": [window]} for day in range(7)],
        "exceptions": [],
        "lineage": _lineage("Calendar", "DAILY"),
    }


def snapshot(
    *orders: Data, machines: Data | None = None, calendar: Data | None = None, **extra: Any
) -> ErpSnapshot:
    """`machines` maps a machine to its center; the default is one press, always open."""
    centers = machines or {"PRESS-1": "PRESS"}
    data: Data = {
        "schema_version": "twinflow.erp/1",
        "as_of": AS_OF,
        "plant_timezone": "UTC",
        "source": {
            "system": "example-erp",
            "instance": "test",
            "extractor": "hand",
            "extractor_version": "1",
            "generation": None,
        },
        "items": [
            {
                "id": "bracket",
                "uom": "piece",
                "attributes": {},
                "lineage": _lineage("Item", "bracket"),
            }
        ],
        "work_centers": [
            {"id": center, "attributes": {}, "lineage": _lineage("Center", center)}
            for center in sorted(set(centers.values()))
        ],
        "machines": [
            {
                "id": machine,
                "work_center_id": center,
                "active": True,
                "calendar_id": calendar["id"] if calendar else None,
                "lineage": _lineage("Machine", machine),
            }
            for machine, center in centers.items()
        ],
        "production_orders": list(orders),
        "calendars": [calendar] if calendar else [],
        **{
            name: []
            for name in (
                "source_issues",
                "boms",
                "routings",
                "labor_pools",
                "sales_order_lines",
                "customers",
                "vendors",
                "purchase_lines",
                "inventory",
            )
        },
        **extra,
    }
    return ErpSnapshot.model_validate(data)


def three_orders(**extra: Any) -> ErpSnapshot:
    """One press. By due date: WO-3 (6 h), WO-2 (8 h), WO-1 (4 h)."""
    return snapshot(
        order("WO-1", "2026-10-07", step("10", 4)),
        order("WO-2", "2026-10-06", step("10", 8)),
        order("WO-3", "2026-10-05", step("10", 6)),
        **extra,
    )


def expedite(number: str) -> ExpediteOverride:
    return ExpediteOverride(
        id="EXP-1", fact_ref="call", reason="customer line is down", hardness="hard", job_id=number
    )


def equal_orders() -> ErpSnapshot:
    """Three orders alike but for their number."""
    return snapshot(*(order(f"WO-{n}", "2026-10-07", step("10", 4)) for n in (1, 2, 3)))
