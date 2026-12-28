"""The order comparison uses the same risk bands and scenario as the engine metrics."""

from typing import Any

from twinflow.application.process_compare import ProcessCompare


def _job(name: str, orders: list[dict[str, Any]]) -> dict[str, Any]:
    forecast = {
        "scenarios": [
            {"scenario": "alternative", "jobs": [{"job": "wrong"}]},
            {"scenario": "today", "jobs": orders},
        ]
    }
    return {"id": name, "result": {"forecast": forecast}}


def test_native_forecasts_match_orders_and_expose_displaced_commitments() -> None:
    initial = _job(
        "baseline",
        [
            {"job": "late", "due_days": 0, "late_chance": 0.5},
            {"job": "safe", "due_days": 3, "late_chance": 0.19},
            {"job": "open", "due_days": 2, "late_chance": None},
            {"job": "same", "due_days": None},
        ],
    )
    changed = _job(
        "changed",
        [
            {"job": "safe", "due_days": 3, "late_chance": 0.2},
            {"job": "late", "due_days": 0, "late_chance": 0.0},
            {"job": "same", "due_days": None},
        ],
    )
    rows, same = ProcessCompare._job_rows([initial, changed])
    assert rows is not None
    assert same == 1
    assert {row["id"]: row["status"] for row in rows} == {
        "late": {"baseline": "late", "changed": "on_time"},
        "safe": {"baseline": "on_time", "changed": "at_risk"},
        "open": {"baseline": "not_done", "changed": None},
    }


def test_missing_forecast_rows_are_not_evidence_of_equal_outcomes() -> None:
    initial = _job("baseline", [{"job": "x", "due_days": 0, "late_chance": 0.2}])
    unknown = {"id": "unknown", "result": {"forecast": {"scenarios": []}}}
    assert ProcessCompare._job_rows([initial, unknown]) == (None, 0)
    published = {
        "id": "report",
        "result": {"forecast": {"jobs": [{"id": "x", "status": "at_risk"}]}},
    }
    assert ProcessCompare._job_rows([initial, published]) == ([], 1)
