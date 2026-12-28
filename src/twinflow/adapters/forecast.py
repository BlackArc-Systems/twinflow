"""Forecasting, the seam a demand/lead-time forecaster plugs into.

Prophet, ARIMA, or a learned model is a separate, later job; this is the interface it
implements (`fit` on a history, `predict` a horizon) so the twin can be *fed* a forecast
without any core change. The forecast feeds demand generation (`demand.py`): the arrival
rate or order size a generator uses can come from a fitted forecaster.

Reference forecasters cover level, seasonal, and intermittent histories.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import numpy as np

from twinflow.modules.registry import Registry


@runtime_checkable
class Forecaster(Protocol):
    """Fit on a history of observations, then predict the next `periods` values."""

    @property
    def name(self) -> str: ...

    def fit(self, history: Sequence[float]) -> None: ...

    def predict(self, periods: int) -> list[float]: ...


@dataclass
class NaiveForecaster:
    """Predict the last observed value, repeated (the honest baseline every
    forecaster must beat)."""

    name: str = "naive"
    _last: float | None = field(default=None, repr=False)

    def fit(self, history: Sequence[float]) -> None:
        if not history:
            raise ValueError("cannot fit a forecaster on empty history")
        self._last = float(history[-1])

    def predict(self, periods: int) -> list[float]:
        if self._last is None:
            raise RuntimeError("NaiveForecaster.predict called before fit")
        return [self._last] * periods


@dataclass
class MovingAverageForecaster:
    """Predict the mean of the last `window` observations, repeated."""

    window: int = 3
    name: str = "moving_average"
    _mean: float | None = field(default=None, repr=False)

    def fit(self, history: Sequence[float]) -> None:
        if not history:
            raise ValueError("cannot fit a forecaster on empty history")
        tail = np.array(history[-self.window :], dtype=float)
        self._mean = float(tail.mean())

    def predict(self, periods: int) -> list[float]:
        if self._mean is None:
            raise RuntimeError("MovingAverageForecaster.predict called before fit")
        return [self._mean] * periods


@dataclass
class SeasonalNaiveForecaster:
    """Repeat the latest complete season, preserving its period positions."""

    season: int = 7
    name: str = "seasonal_naive"
    _values: tuple[float, ...] = field(default=(), repr=False)

    def fit(self, history: Sequence[float]) -> None:
        if self.season < 2 or len(history) < self.season:
            raise ValueError("Seasonal naive requires a complete season of at least two periods")
        self._values = tuple(float(value) for value in history[-self.season :])

    def predict(self, periods: int) -> list[float]:
        if not self._values:
            raise RuntimeError("SeasonalNaiveForecaster.predict called before fit")
        return [self._values[index % self.season] for index in range(periods)]


@dataclass
class IntermittentForecaster:
    """Croston's estimate with the Syntetos–Boylan bias adjustment."""

    alpha: float = 0.1
    name: str = "intermittent"
    _rate: float | None = field(default=None, repr=False)

    def fit(self, history: Sequence[float]) -> None:
        if not history or not 0 < self.alpha < 1:
            raise ValueError(
                "Intermittent demand requires history and alpha strictly between 0 and 1"
            )
        demand = [(index, float(value)) for index, value in enumerate(history) if value > 0]
        if not demand:
            self._rate = 0.0
            return
        previous, size = demand[0]
        interval = float(previous + 1)
        for index, value in demand[1:]:
            size += self.alpha * (value - size)
            interval += self.alpha * (index - previous - interval)
            previous = index
        self._rate = (1 - self.alpha / 2) * size / interval

    def predict(self, periods: int) -> list[float]:
        if self._rate is None:
            raise RuntimeError("IntermittentForecaster.predict called before fit")
        return [self._rate] * periods


FORECASTERS: Registry[Forecaster] = Registry("forecaster")
FORECASTERS.register("naive", NaiveForecaster)
FORECASTERS.register("moving_average", MovingAverageForecaster)
FORECASTERS.register("seasonal_naive", SeasonalNaiveForecaster)
FORECASTERS.register("intermittent", IntermittentForecaster)
