"""The report limits of a policy: unset by default, merged over the project's, checked together."""

from __future__ import annotations

from dataclasses import asdict, fields
from typing import Any

import pytest
from pydantic import ValidationError

from twinflow.alerts import (
    DEFAULT_ALERTS,
    DEFAULT_REPORT_ALERTS,
    ForecastLimits,
    RunReportSettings,
    StockAlertSettings,
)
from twinflow.flow import AlertRecords, alert_records
from twinflow.flow.policy import PolicyError, SchedulingPolicy, policy_ref, resolve

PROJECT_STOCK = StockAlertSettings(low_cover_days=4.0, high_cover_days=12.0)
PROJECT_FORECAST = ForecastLimits(late_chance=0.6, risk_chance=0.3, many_late=0.4)


def _policy(**alerts: Any) -> SchedulingPolicy:
    return SchedulingPolicy.model_validate({"id": "shop", "version": 1, "alerts": alerts})


def _records(**alerts: Any) -> AlertRecords:
    return alert_records(_policy(**alerts), stock=PROJECT_STOCK, forecast=PROJECT_FORECAST)


def test_an_empty_section_keeps_the_projects_limits() -> None:
    assert _records() == AlertRecords(PROJECT_STOCK, DEFAULT_REPORT_ALERTS, PROJECT_FORECAST)


def test_without_a_project_the_engines_limits_apply() -> None:
    assert alert_records("default") == AlertRecords(DEFAULT_ALERTS, DEFAULT_REPORT_ALERTS, None)


@pytest.mark.parametrize(
    ("section", "setting", "value"),
    [
        ("stock", "low_cover_days", 5),
        ("stock", "high_cover_days", 20),
        ("stock", "long_check_days", 90),
        ("stock", "touchy_spread", 0.5),
        ("stock", "late_gain_share", 0.5),
        ("stock", "more_stock_ratio", 2),
        ("stock", "runs_short_share", 0.2),
        ("stock", "end_stock_ratio", 0.9),
        ("run_report", "late_chance", 0.4),
        ("run_report", "risk_chance", 0.1),
        ("run_report", "choke_busy", 0.9),
        ("run_report", "next_busy", 0.6),
        ("run_report", "many_late_on_time", 0.8),
        ("run_report", "small_gain", 0.05),
        ("forecast", "late_chance", 0.5),
        ("forecast", "risk_chance", 0.1),
        ("forecast", "many_late_share", 0.25),
    ],
)
def test_one_limit_changes_one_field_and_keeps_the_rest(
    section: str, setting: str, value: float
) -> None:
    expected = asdict(_records())
    field = "many_late" if setting == "many_late_share" else setting
    assert expected[section][field] != value
    expected[section][field] = value
    assert asdict(_records(**{section: {setting: value}})) == expected


def test_the_records_name_every_limit_in_force() -> None:
    stored = asdict(_records())
    kinds = {"stock": StockAlertSettings, "run_report": RunReportSettings}
    for section, kind in {**kinds, "forecast": ForecastLimits}.items():
        assert set(stored[section]) == {field.name for field in fields(kind)}
        assert None not in stored[section].values()
        assert len(stored[section]) == len(type(getattr(_policy().alerts, section)).model_fields)


def test_a_policy_limit_that_conflicts_with_the_project_names_both_values() -> None:
    with pytest.raises(PolicyError) as caught:
        _records(forecast={"late_chance": 0.2})
    assert caught.value.code == "limits_conflict"
    assert str(caught.value) == (
        "alerts.forecast.risk_chance = 0.3 (from the project) must be at most "
        "alerts.forecast.late_chance = 0.2 (from the policy)"
    )


def test_a_conflict_with_an_engine_default_says_so() -> None:
    with pytest.raises(PolicyError) as caught:
        alert_records(_policy(stock={"low_cover_days": 10}))
    assert str(caught.value) == (
        "alerts.stock.low_cover_days = 10 (from the policy) must be below "
        "alerts.stock.high_cover_days = 10 (from the engine default)"
    )
    with pytest.raises(PolicyError, match=r"next_busy = 0.75 \(from the engine default\)"):
        alert_records(_policy(run_report={"choke_busy": 0.7}))


def test_a_forecast_limit_needs_the_projects_numbers() -> None:
    with pytest.raises(PolicyError) as caught:
        alert_records(_policy(forecast={"late_chance": 0.5}))
    assert caught.value.code == "forecast_limits_missing"


@pytest.mark.parametrize(
    "alerts",
    [
        {"stock": {"low_cover_days": 0}},
        {"stock": {"long_check_days": 0}},
        {"stock": {"runs_short_share": 1.5}},
        {"run_report": {"small_gain": -0.1}},
        {"forecast": {"many_late_share": 2}},
        {"forecast": {"many_late": 0.5}},
    ],
)
def test_a_limit_outside_its_range_or_unknown_is_refused(alerts: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _policy(**alerts)


def test_the_digest_of_the_default_policy_is_frozen() -> None:
    """Stored plans name this digest. Leave a new field out of the document at its default."""
    assert policy_ref(resolve("default")).digest == (
        "80e71ca7e3437e34dc43ca5069285792937816e11d56e86dc511e9264953b618"
    )


def test_an_empty_section_stays_out_of_the_document_and_a_set_one_reads_back() -> None:
    assert "alerts" not in _policy().model_dump(mode="json")
    chosen = _policy(stock={"low_cover_days": 5})
    assert resolve(chosen.model_dump(mode="json")) == chosen
    assert policy_ref(chosen).digest != policy_ref(_policy()).digest
