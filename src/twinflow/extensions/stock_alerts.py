"""The stock and report thresholds, under the name the reports and extensions import.

The record lives in `twinflow.state` because the family view, which sits below this package,
reads its low and high days of cover from the same place.
"""

from __future__ import annotations

from twinflow.state.stock_alerts import DEFAULT_ALERTS, StockAlertSettings

__all__ = ["DEFAULT_ALERTS", "StockAlertSettings"]
