"""The family view's low and high bands come from the one `StockAlertSettings` record."""

from __future__ import annotations

from twinflow.extensions import stock_alerts as extension_names
from twinflow.state.groups import GroupedView, default_views, parse_state_groups
from twinflow.state.stock_alerts import DEFAULT_ALERTS, StockAlertSettings


def _bounds(view: GroupedView) -> list[float | None]:
    assert view.stock is not None
    return [level.below for level in view.stock.levels]


def test_the_default_bands_are_the_records_defaults() -> None:
    assert _bounds(default_views()["family"]) == [3.0, 10.0, None]
    assert (DEFAULT_ALERTS.low_cover_days, DEFAULT_ALERTS.high_cover_days) == (3.0, 10.0)


def test_the_extensions_module_names_the_same_record() -> None:
    assert extension_names.StockAlertSettings is StockAlertSettings
    assert extension_names.DEFAULT_ALERTS is DEFAULT_ALERTS


def test_changed_days_move_the_bands_of_the_family_view() -> None:
    alerts = StockAlertSettings(low_cover_days=5, high_cover_days=20)
    views, issues = parse_state_groups(None, alerts=alerts)
    assert issues == []
    for family in (views["family"], default_views(alerts)["family"]):
        assert _bounds(family) == [5, 20, None]
