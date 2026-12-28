"""`twinflow.alerts`: the one home of the limits a policy or a planner may set."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, asdict

import pytest

from twinflow import alerts
from twinflow.alerts import ForecastLimits, RunReportSettings, StockAlertSettings
from twinflow.extensions import stock_alerts as extensions_path
from twinflow.report import report_alerts as report_path
from twinflow.state import stock_alerts as state_path


def test_old_import_paths_name_the_same_records() -> None:
    assert state_path.StockAlertSettings is StockAlertSettings
    assert extensions_path.StockAlertSettings is StockAlertSettings
    assert report_path.RunReportSettings is RunReportSettings
    assert state_path.DEFAULT_ALERTS is extensions_path.DEFAULT_ALERTS is alerts.DEFAULT_ALERTS
    assert report_path.DEFAULT_REPORT_ALERTS is alerts.DEFAULT_REPORT_ALERTS


def test_forecast_limits_have_no_defaults_because_the_numbers_live_in_the_yaml_file() -> None:
    with pytest.raises(TypeError):
        ForecastLimits()  # type: ignore[call-arg]
    limits = ForecastLimits(late_chance=0.5, risk_chance=0.2, many_late=0.4)
    assert asdict(limits) == {"late_chance": 0.5, "risk_chance": 0.2, "many_late": 0.4}
    with pytest.raises(FrozenInstanceError):
        limits.late_chance = 0.6  # type: ignore[misc]


@pytest.mark.parametrize(
    "changes", [{"late_chance": 1.5}, {"many_late": -0.1}, {"late_chance": 0.1}]
)
def test_forecast_limits_that_cannot_hold_are_refused(changes: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must"):
        ForecastLimits(**{"late_chance": 0.5, "risk_chance": 0.2, "many_late": 0.5, **changes})
