"""The limits a planner or a policy may change, as plain records, each number written once.

These are business choices: how few days of cover is "low", at what chance an order is
called late. The reports, the state views, the process twin and the flow policy all read
these records, so this module imports the standard library alone. Drawing detail (a colour
scale's top, rounding) stays where it is drawn.

A project's own file applies by default; a record that a caller passes wins over it.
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


@dataclass(frozen=True)
class RunReportSettings:
    """When the run and sweep reports call an order, a work centre or a change by its name.

    Every value is a share from 0 to 1.
    """

    late_chance: float = 0.5
    """An order late in at least this share of the test runs is late."""
    risk_chance: float = 0.2
    """Under `late_chance`, an order at this share or more is at risk."""
    choke_busy: float = 0.95
    """The busiest work centre is the choke point when it is at least this busy."""
    next_busy: float = 0.75
    """Any other work centre at least this busy is next to choke."""
    many_late_on_time: float = 0.7
    """The report reads "many late" when the on-time share is below this."""
    small_gain: float = 0.02
    """Two changes on the same lever whose on-time shares differ by less than this: the
    smaller change ranks first and the bigger one says it is not worth it."""

    def __post_init__(self) -> None:
        if not 0 <= self.risk_chance <= self.late_chance <= 1:
            raise ValueError("risk_chance must be at most late_chance, both from 0 to 1")
        if not 0 <= self.next_busy <= self.choke_busy <= 1:
            raise ValueError("next_busy must be at most choke_busy, both from 0 to 1")
        if not 0 <= self.many_late_on_time <= 1:
            raise ValueError("many_late_on_time must be from 0 to 1")
        if not 0 <= self.small_gain <= 1:
            raise ValueError("small_gain must be from 0 to 1")


@dataclass(frozen=True)
class ForecastLimits:
    """When a process forecast calls open jobs late. Every value is a share from 0 to 1.

    There are no defaults here: the numbers live in `process/process-defaults.yaml`, which a
    project may override. `twinflow.process.forecast_limits` reads them for a project.
    """

    late_chance: float
    """An open job this likely to be late is likely late, and goes on the late list."""
    risk_chance: float
    """Under `late_chance`, a job at this chance or more is at risk."""
    many_late: float
    """The forecast reads "many late" when more than this share of the jobs is likely late.
    `RunReportSettings.many_late_on_time` is another measure: a share of orders on time."""

    def __post_init__(self) -> None:
        if not 0 <= self.risk_chance <= self.late_chance <= 1:
            raise ValueError(
                f"risk_chance ({self.risk_chance:g}) must be at most late_chance "
                f"({self.late_chance:g}), both from 0 to 1"
            )
        if not 0 <= self.many_late <= 1:
            raise ValueError("many_late must be from 0 to 1")


DEFAULT_ALERTS = StockAlertSettings()
DEFAULT_REPORT_ALERTS = RunReportSettings()

__all__ = [
    "DEFAULT_ALERTS",
    "DEFAULT_REPORT_ALERTS",
    "ForecastLimits",
    "RunReportSettings",
    "StockAlertSettings",
]
