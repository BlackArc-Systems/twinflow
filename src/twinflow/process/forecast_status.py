"""Shared deadline-risk categories for retained process forecasts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

RiskStatus = Literal["no_due_date", "not_done", "late", "at_risk", "on_time"]
DEFAULT_LATE_CHANCE = 0.5
DEFAULT_RISK_CHANCE = 0.2
STATUS_VALUES = frozenset({"no_due_date", "not_done", "late", "at_risk", "on_time"})


def classify_forecast(
    due: float | None,
    chance: float | None,
    *,
    late_chance: float = DEFAULT_LATE_CHANCE,
    risk_chance: float = DEFAULT_RISK_CHANCE,
) -> RiskStatus:
    if due is None:
        return "no_due_date"
    if chance is None:
        return "not_done"
    if chance >= late_chance:
        return "late"
    if chance >= risk_chance:
        return "at_risk"
    return "on_time"


def forecast_status(row: Mapping[str, Any]) -> str:
    """Read a recorded category, with the historical classification for old saved runs."""
    recorded = row.get("status")
    if isinstance(recorded, str) and recorded in STATUS_VALUES:
        return recorded
    return classify_forecast(row.get("due_days"), row.get("late_chance"))
