"""Run and sweep report thresholds a planner may change, each written once.

These are business choices: at what chance an order is called late, how busy a choke point
is. The report builders take an optional `alerts` argument; the defaults are the numbers the
reports always used.
"""

from __future__ import annotations

from dataclasses import dataclass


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
    """An on-time share under this reads "many late"."""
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


DEFAULT_REPORT_ALERTS = RunReportSettings()

__all__ = ["DEFAULT_REPORT_ALERTS", "RunReportSettings"]
