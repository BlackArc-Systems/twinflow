"""Stock and report thresholds a planner may change, each written once.

These are business choices: how few days of cover is "low", how much more stock earns a
warning. The functions that use them take an optional `alerts` argument; the defaults are the
numbers the reports always used. Drawing detail (a colour scale's top, rounding) stays where
it is drawn. The family view of a state map uses the same low and high days.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StockAlertSettings:
    """When the stock pictures and the race report call something low, long or worth a look."""

    low_cover_days: float = 3.0
    """Stock that lasts fewer days than this is low."""
    high_cover_days: float = 10.0
    """Stock that lasts at least this many days is high; between the two it is medium."""
    long_check_days: int = 180
    """Length of the longer run that checks the yearly gain."""
    touchy_spread: float = 0.25
    """A rule is touchy when its settings spread more than this share of the best dollars."""
    late_gain_share: float = 0.75
    """Caution when the pick is behind today's rule past this share of the run."""
    more_stock_ratio: float = 1.5
    """Caution when the pick holds at least this many times today's stock."""
    runs_short_share: float = 0.10
    """Caution when a family is out of stock more than this share of days."""
    end_stock_ratio: float = 0.7
    """Caution when the pick ends the run below this share of today's ending stock."""

    def __post_init__(self) -> None:
        if not 0 < self.low_cover_days < self.high_cover_days:
            raise ValueError("low_cover_days must be above 0 and below high_cover_days")
        if self.long_check_days < 1:
            raise ValueError("long_check_days must be at least 1")


DEFAULT_ALERTS = StockAlertSettings()

__all__ = ["DEFAULT_ALERTS", "StockAlertSettings"]
