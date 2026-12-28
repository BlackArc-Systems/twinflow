"""Demand forecast per item and warehouse, with a method chosen by backtest.

`forecast_demand` is a pure function: dated quantities in, one row for each coming period out.
It reads no clock, draws no random number and computes in `Decimal`, so the same history gives
the same answer in any order. See docs/demand-forecast.md.

The float `Forecaster` classes in `forecast.py` feed the simulation; they stay as they are.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date as Date
from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter

MIN_HISTORY = 8
"""Full periods from the first demand that a forecast needs."""
MIN_DEMANDS = 2
"""Periods with demand that a forecast needs."""
MAX_HISTORY = 520
"""Only the newest periods count, so one mistyped old date cannot slow a run down."""
MAX_TEST = 26
MAX_HORIZON = 104
SMOOTHING = Decimal("0.2")
CROSTON_SMOOTHING = Decimal("0.1")
LUMPY_INTERVAL = Decimal("1.32")
"""Demand is lumpy from this average number of periods per demand (Syntetos and Boylan)."""
ZERO = Decimal(0)
QUANTITY_PLACES = Decimal("0.001")
PERCENT_PLACES = Decimal("0.01")
TIE_PLACES = Decimal("1E-9")
"""Errors closer than this are a tie; it hides the last digits of a division."""
DIGITS = 50
"""Enough for the square of the largest quantity with the places of a tie."""

PeriodName = Literal["week", "month"]
History = Sequence[Decimal]


def _no_float(value: object) -> object:
    if isinstance(value, float | bool):
        raise ValueError("give a quantity as a decimal string, not as a float")
    return value


Quantity = Annotated[
    Decimal,
    BeforeValidator(_no_float),
    Field(ge=0, le=Decimal("1E12"), decimal_places=6, allow_inf_nan=False),
]
Name = Annotated[str, Field(min_length=1, max_length=200)]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DemandRecord(_Record):
    """The quantity that was asked for on one day, in plant time."""

    item: Name
    warehouse: Name
    date: Date
    quantity: Quantity


class ForecastRow(_Record):
    """The expected total demand of one period."""

    item: str
    warehouse: str
    period_start: Date
    period_end: Date
    quantity: str
    method: str
    error_percent: str | None


class SeriesForecast(_Record):
    """One item in one warehouse. Without a forecast there are no rows, and `reason` says why."""

    item: str
    warehouse: str
    status: Literal["forecast", "no_forecast"]
    method: str | None = None
    reason: str
    error_percent: str | None = None
    error_reason: str | None = None
    history_periods: int
    rows: tuple[ForecastRow, ...] = ()


class DemandForecast(_Record):
    """`error_percent` is the sum of absolute errors over the sum of actuals, in the backtest."""

    as_of: Date
    period: PeriodName
    horizon: int
    history_through: Date
    error_measure: Literal["backtest_wape_percent"] = "backtest_wape_percent"
    series: tuple[SeriesForecast, ...]


# --- periods --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    """A calendar period by number: `number` of a date, and the first day of a number."""

    name: PeriodName
    season: int
    window: int
    number: Callable[[Date], int]
    start: Callable[[int], Date]


PERIODS: Mapping[PeriodName, Period] = {
    # Day 1 of the calendar was a Monday, so whole weeks count from there.
    "week": Period(
        "week",
        season=52,
        window=4,
        number=lambda day: (day.toordinal() - 1) // 7,
        start=lambda number: Date.fromordinal(number * 7 + 1),
    ),
    "month": Period(
        "month",
        season=12,
        window=3,
        number=lambda day: day.year * 12 + day.month - 1,
        start=lambda number: Date(number // 12, number % 12 + 1, 1),
    ),
}


# --- methods --------------------------------------------------------------------------------------


def naive(history: History, period: Period, horizon: int) -> list[Decimal]:
    """The last period again."""
    return [history[-1]] * horizon


def seasonal_naive(history: History, period: Period, horizon: int) -> list[Decimal]:
    """The same period of the last year again."""
    year = history[-period.season :]
    return [year[step % period.season] for step in range(horizon)]


def moving_average(history: History, period: Period, horizon: int) -> list[Decimal]:
    """The mean of the last few periods."""
    tail = history[-period.window :]
    return [sum(tail, ZERO) / len(tail)] * horizon


def exponential_smoothing(history: History, period: Period, horizon: int) -> list[Decimal]:
    """A level that moves a fifth of the way to each new period, from the first period on."""
    level = history[0]
    for quantity in history[1:]:
        level += SMOOTHING * (quantity - level)
    return [level] * horizon


def croston_sba(history: History, period: Period, horizon: int) -> list[Decimal]:
    """Croston: the smoothed size of a demand over the smoothed periods between two demands.

    The factor is the correction of Syntetos and Boylan; plain Croston forecasts too much.
    """
    size: Decimal | None = None
    interval: Decimal | None = None
    waited = 0
    for quantity in history:
        waited += 1
        if not quantity:
            continue
        if size is None:
            size = quantity
        else:
            size += CROSTON_SMOOTHING * (quantity - size)
            gap = Decimal(waited)
            interval = gap if interval is None else interval + CROSTON_SMOOTHING * (gap - interval)
        waited = 0
    if size is None or interval is None:
        raise ValueError("Croston needs two demands")
    return [(1 - CROSTON_SMOOTHING / 2) * size / interval] * horizon


def _always(history: History, period: Period) -> str | None:
    return None


def _needs_a_year(history: History, period: Period) -> str | None:
    if len(history) >= period.season:
        return None
    return f"it needs {period.season} {period.name}s before the test"


def _needs_lumpy_demand(history: History, period: Period) -> str | None:
    demands = sum(1 for quantity in history if quantity)
    if demands >= MIN_DEMANDS and len(history) >= LUMPY_INTERVAL * demands:
        return None
    return "the demand before the test is not lumpy"


@dataclass(frozen=True)
class Method:
    """A way to forecast. `unfit` says why it cannot be tried on a history, or None."""

    name: str
    forecast: Callable[[History, Period, int], list[Decimal]]
    unfit: Callable[[History, Period], str | None] = _always


METHODS: tuple[Method, ...] = (
    Method("naive", naive),
    Method("seasonal_naive", seasonal_naive, _needs_a_year),
    Method("moving_average", moving_average),
    Method("exponential_smoothing", exponential_smoothing),
    Method("croston_sba", croston_sba, _needs_lumpy_demand),
)
"""Simplest first: on a tie the earlier one wins. A new method is one more line here."""


# --- the choice -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Choice:
    method: Method
    reason: str
    error_percent: str | None
    error_reason: str | None


def _backtest(
    method: Method, history: History, period: Period, horizon: int, test: int
) -> list[Decimal]:
    """The absolute errors of forecasts made at the start of each test period.

    Each one sees only the periods before it, and looks up to `horizon` periods ahead.
    """
    errors: list[Decimal] = []
    for origin in range(len(history) - test, len(history)):
        actuals = history[origin : origin + horizon]
        forecast = method.forecast(history[:origin], period, len(actuals))
        errors.extend(abs(f - a) for f, a in zip(forecast, actuals, strict=True))
    return errors


def _choose(history: History, period: Period, horizon: int) -> _Choice:
    """The method with the lowest squared error in the backtest; the answer reports its WAPE.

    Absolute error would favor a forecast of zero when most periods have no demand.
    """
    test = min(len(history) // 4, MAX_TEST)
    before = history[:-test]
    left_out = {m.name: why for m in METHODS if (why := m.unfit(before, period)) is not None}
    tried = [m for m in METHODS if m.name not in left_out]
    errors = {m.name: _backtest(m, history, period, horizon, test) for m in tried}
    ranks = {
        name: sum((e * e for e in each), ZERO).quantize(TIE_PLACES) for name, each in errors.items()
    }
    best = min(tried, key=lambda m: ranks[m.name])  # the first of equals, so the simplest
    tied = [m.name for m in tried if ranks[m.name] == ranks[best.name] and m is not best]
    reason = (
        f"{best.name} had the lowest squared error in the backtest of {len(tried)} methods "
        f"over the last {test} {period.name}s."
    )
    if tied:
        reason += f" It is the simplest of a tie with {', '.join(tied)}."
    for name, why in left_out.items():
        reason += f" {name} was not tried: {why}."
    actuals = sum(
        (sum(history[at : at + horizon], ZERO) for at in range(len(history) - test, len(history))),
        ZERO,
    )
    if not actuals:
        none = f"The last {test} {period.name}s had no demand, so there is no error to divide by."
        return _Choice(best, reason, None, none)
    percent = _text(100 * sum(errors[best.name], ZERO) / actuals, PERCENT_PLACES)
    return _Choice(best, reason, percent, None)


def _too_little(history: History, period: Period) -> str | None:
    """Why this history gives no forecast, or None."""
    demands = sum(1 for quantity in history if quantity)
    if not demands:
        return f"There is no demand before the running {period.name}."
    if len(history) < MIN_HISTORY:
        return (
            f"The first demand is {len(history)} full {period.name}(s) back; "
            f"{MIN_HISTORY} are needed."
        )
    if demands < MIN_DEMANDS:
        return f"Only {demands} {period.name} had demand; {MIN_DEMANDS} are needed."
    return None


def _text(value: Decimal, places: Decimal) -> str:
    return format(value.quantize(places, rounding=ROUND_HALF_EVEN), "f")


# --- the function ---------------------------------------------------------------------------------

_HISTORY = TypeAdapter(list[DemandRecord])
_AS_OF: TypeAdapter[Date] = TypeAdapter(Date)
_PERIOD: TypeAdapter[PeriodName] = TypeAdapter(PeriodName)
_HORIZON: TypeAdapter[int] = TypeAdapter(Annotated[int, Field(strict=True, ge=1, le=MAX_HORIZON)])


def forecast_demand(
    history: Iterable[DemandRecord | Mapping[str, Any]],
    *,
    as_of: Date | str,
    period: PeriodName,
    horizon: int,
) -> DemandForecast:
    """The demand of the next `horizon` weeks or months for each item and warehouse.

    The first row is the running period, the one that holds `as_of`. That period and later
    dates are not history. Raises `pydantic.ValidationError` on bad input.
    """
    records = _HISTORY.validate_python(list(history))
    today = _AS_OF.validate_python(as_of)
    calendar = PERIODS[_PERIOD.validate_python(period)]
    horizon = _HORIZON.validate_python(horizon)
    running = calendar.number(today)
    with localcontext(Context(prec=DIGITS, rounding=ROUND_HALF_EVEN)):
        demand: dict[tuple[str, str], dict[int, Decimal]] = defaultdict(dict)
        for record in records:
            periods = demand[record.item, record.warehouse]
            number = calendar.number(record.date)
            if number < running and record.quantity:
                periods[number] = periods.get(number, ZERO) + record.quantity
        series = tuple(
            _forecast(key, _filled(demand[key], running), calendar, running, horizon)
            for key in sorted(demand)
        )
    return DemandForecast(
        as_of=today,
        period=calendar.name,
        horizon=horizon,
        history_through=calendar.start(running) - timedelta(days=1),
        series=series,
    )


def _filled(demand: Mapping[int, Decimal], running: int) -> list[Decimal]:
    """Every period from the first demand up to the running one; no demand counts as zero."""
    first = max(min(demand, default=running), running - MAX_HISTORY)
    return [demand.get(number, ZERO) for number in range(first, running)]


def _forecast(
    key: tuple[str, str], history: History, period: Period, running: int, horizon: int
) -> SeriesForecast:
    item, warehouse = key
    lacking = _too_little(history, period)
    if lacking is not None:
        return SeriesForecast(
            item=item,
            warehouse=warehouse,
            status="no_forecast",
            reason=lacking,
            error_reason="There is no forecast to test.",
            history_periods=len(history),
        )
    choice = _choose(history, period, horizon)
    quantities = choice.method.forecast(history, period, horizon)
    return SeriesForecast(
        item=item,
        warehouse=warehouse,
        status="forecast",
        method=choice.method.name,
        reason=choice.reason,
        error_percent=choice.error_percent,
        error_reason=choice.error_reason,
        history_periods=len(history),
        rows=tuple(
            ForecastRow(
                item=item,
                warehouse=warehouse,
                period_start=period.start(number),
                period_end=period.start(number + 1) - timedelta(days=1),
                quantity=_text(quantity, QUANTITY_PLACES),
                method=choice.method.name,
                error_percent=choice.error_percent,
            )
            for number, quantity in enumerate(quantities, start=running)
        ),
    )
