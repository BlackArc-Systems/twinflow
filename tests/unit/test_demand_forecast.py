"""`forecast_demand`: each method by hand, the choice, lumpy demand and too little history."""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Any

import pytest
from pydantic import ValidationError

from twinflow.adapters import demand_forecast as module
from twinflow.adapters import forecast_demand
from twinflow.adapters.demand_forecast import METHODS, PERIODS, DemandForecast, SeriesForecast

AS_OF = date(2026, 12, 24)  # a Thursday; its week starts on Monday 2026-12-21
WEEK, MONTH = PERIODS["week"], PERIODS["month"]


def _numbers(*values: str | int) -> list[Decimal]:
    return [Decimal(value) for value in values]


def _weeks(*quantities: str | int, item: str = "P-1", warehouse: str = "MAIN") -> list[Any]:
    """One record per week, on its Wednesday; the last one is the week before the running one."""
    first = date(2026, 12, 23) - timedelta(weeks=len(quantities))
    return [
        {
            "item": item,
            "warehouse": warehouse,
            "date": (first + timedelta(weeks=at)).isoformat(),
            "quantity": str(quantity),
        }
        for at, quantity in enumerate(quantities)
    ]


def _run(history: list[Any], horizon: int = 1, **changes: Any) -> DemandForecast:
    return forecast_demand(
        history, **{"as_of": AS_OF, "period": "week", "horizon": horizon, **changes}
    )


def _one(history: list[Any], horizon: int = 1, **changes: Any) -> SeriesForecast:
    (series,) = _run(history, horizon, **changes).series
    return series


# --- each method by hand --------------------------------------------------------------------------


def test_naive_repeats_the_last_period() -> None:
    assert module.naive(_numbers(5, 9, 7), WEEK, 2) == _numbers(7, 7)


def test_seasonal_naive_repeats_the_last_year_and_starts_again_after_it() -> None:
    history = _numbers(*range(1, 15))  # 14 months: the last year is 3 to 14
    assert module.seasonal_naive(history, MONTH, 13) == _numbers(*range(3, 15), 3)


def test_moving_average_takes_four_weeks_or_three_months() -> None:
    history = _numbers(100, 4, 8, 6, 12)
    assert module.moving_average(history, WEEK, 2) == _numbers("7.5", "7.5")  # 30 / 4
    assert module.moving_average(_numbers(100, 4, 8, 6), MONTH, 1) == _numbers(6)  # 18 / 3


def test_exponential_smoothing_moves_a_fifth_of_the_way() -> None:
    # 10; then 10 + 0.2 x 10 = 12; then 12 + 0.2 x (2 - 12) = 10
    assert module.exponential_smoothing(_numbers(10, 20, 2), WEEK, 2) == _numbers(10, 10)


def test_croston_divides_the_smoothed_size_by_the_smoothed_interval() -> None:
    # sizes 10, 20, 11: 10; 10 + 0.1 x 10 = 11; 11 + 0.1 x 0 = 11
    # intervals 2, then 4: 2; 2 + 0.1 x 2 = 2.2. Rate 11 / 2.2 = 5, times 0.95 = 4.75
    history = _numbers(10, 0, 20, 0, 0, 0, 11, 0)
    assert module.croston_sba(history, WEEK, 1) == _numbers("4.75")


# --- the error and the choice ---------------------------------------------------------------------


def test_the_error_is_the_backtest_wape_worked_by_hand() -> None:
    """8 weeks, so the last 2 are the test. For one week ahead:

    naive             4 and 4, squared 16 + 16 = 32
    moving average    4 and 1, squared 16 + 1 = 17
    smoothing         4 and 0.8, squared 16 + 0.64 = 16.64, the lowest
    WAPE of smoothing (4 + 0.8) / (14 + 10) = 20 percent
    The forecast itself uses all 8 weeks: 10.8 + 0.2 x (10 - 10.8) = 10.64.
    """
    series = _one(_weeks(10, 10, 10, 10, 10, 10, 14, 10))
    assert (series.method, series.error_percent) == ("exponential_smoothing", "20.00")
    assert series.rows[0].quantity == "10.640"
    assert series.reason == (
        "exponential_smoothing had the lowest squared error in the backtest of 3 methods "
        "over the last 2 weeks. "
        "seasonal_naive was not tried: it needs 52 weeks before the test. "
        "croston_sba was not tried: the demand before the test is not lumpy."
    )


def test_the_backtest_looks_as_far_ahead_as_the_horizon() -> None:
    """Two weeks ahead, the first test forecast is judged on both test weeks.

    smoothing: |14 - 10| + |10 - 10| at the first, |10 - 10.8| at the second = 4.8
    actuals: 14 + 10 at the first, 10 at the second = 34; 4.8 / 34 = 14.12 percent
    """
    series = _one(_weeks(10, 10, 10, 10, 10, 10, 14, 10), horizon=2)
    assert (series.method, series.error_percent) == ("exponential_smoothing", "14.12")


def test_on_a_tie_the_simplest_method_wins() -> None:
    series = _one(_weeks(*[6] * 8), horizon=3)
    assert (series.method, series.error_percent) == ("naive", "0.00")
    assert "simplest of a tie with moving_average, exponential_smoothing" in series.reason
    assert [row.quantity for row in series.rows] == ["6.000"] * 3


def test_a_step_up_is_followed_by_the_naive_method() -> None:
    assert _one(_weeks(10, 10, 10, 10, 10, 10, 30, 30)).method == "naive"


def test_noise_around_a_level_is_averaged() -> None:
    assert _one(_weeks(*[8, 12] * 8)).method == "moving_average"


def test_a_yearly_pattern_is_found_once_there_is_a_year_before_the_test() -> None:
    year = [10, 10, 10, 50, 90, 50, 10, 10, 10, 20, 30, 20]
    history = [
        {"item": "P-1", "warehouse": "MAIN", "date": f"{y}-{m + 1:02d}-15", "quantity": year[m]}
        for y in (2024, 2025)
        for m in range(12)
    ]
    series = _one(history, horizon=5, as_of="2026-01-10", period="month")
    assert (series.method, series.error_percent) == ("seasonal_naive", "0.00")
    assert [row.quantity for row in series.rows] == [f"{q}.000" for q in year[:5]]


def test_lumpy_demand_is_spread_over_the_weeks_between() -> None:
    """12 every third week. Size 12, interval 3: 12 / 3 x 0.95 = 3.8 a week."""
    series = _one(_weeks(*[12, 0, 0] * 8), horizon=4)
    assert series.method == "croston_sba"
    assert [row.quantity for row in series.rows] == ["3.800"] * 4


def test_lumpy_demand_is_not_forecast_as_zero_after_a_quiet_spell() -> None:
    """Two weeks of 12, then eight of nothing. The naive forecast of 0 has the lowest absolute
    error (24 in ten weeks), but its squared error is the higher one."""
    series = _one(_weeks(*[12, 12, *[0] * 8] * 4))
    assert series.method == "croston_sba"
    assert Decimal(series.rows[0].quantity) > 0


def test_the_largest_quantities_are_no_problem() -> None:
    assert _one(_weeks(*["1000000000000", "0.000001"] * 8), horizon=8).status == "forecast"


def test_a_method_that_only_a_later_period_makes_possible_is_not_tried() -> None:
    """The choice sees nothing of the test: the zeros start only there."""
    series = _one(_weeks(*[5] * 9, 0, 0, 0))
    assert "croston_sba was not tried" in series.reason


def test_a_new_method_is_one_more_line(monkeypatch: pytest.MonkeyPatch) -> None:
    last_two = module.Method("last_two", lambda h, period, n: [(h[-1] + h[-2]) / 2] * n)
    monkeypatch.setattr(module, "METHODS", (*METHODS, last_two))
    # from the third week on, each week is the mean of the two before it
    assert _one(_weeks(64, 128, 96, 112, 104, 108, 106, 107)).method == "last_two"


# --- history --------------------------------------------------------------------------------------


def test_weeks_without_demand_are_zero_from_the_first_demand_on() -> None:
    history = _weeks(0, 0, 8, 0, 0, 0, 8, 0, 0, 0, 8, 0)
    with_zeros = _one(history)
    assert with_zeros.history_periods == 10
    assert _one([row for row in history if row["quantity"] != "0"]) == with_zeros


def test_the_running_week_and_later_dates_are_not_history() -> None:
    history = _weeks(*[6] * 8)
    late = [{**history[0], "date": day, "quantity": "999"} for day in ("2026-12-21", "2027-01-05")]
    assert _run([*history, *late]) == _run(history)
    on_monday = _run(history, as_of="2026-12-21")
    assert on_monday.series == _run(history).series
    assert on_monday.history_through == date(2026, 12, 20)


def test_rows_start_with_the_running_period() -> None:
    weeks = _one(_weeks(*[6] * 8), horizon=2).rows
    assert [(str(r.period_start), str(r.period_end)) for r in weeks] == [
        ("2026-12-21", "2026-12-27"),
        ("2026-12-28", "2027-01-03"),
    ]
    history = [{**_weeks(1)[0], "date": f"2026-{m:02d}-28", "quantity": 5} for m in range(3, 12)]
    months = _one(history, horizon=3, period="month").rows
    assert [str(r.period_end) for r in months] == ["2026-12-31", "2027-01-31", "2027-02-28"]


@pytest.mark.parametrize(
    ("quantities", "periods", "reason"),
    [
        ([5] * 7, 7, "The first demand is 7 full week(s) back; 8 are needed."),
        ([5, *[0] * 9], 10, "Only 1 week had demand; 2 are needed."),
        ([0] * 9, 0, "There is no demand before the running week."),
    ],
)
def test_too_little_history_gives_a_reason_and_no_number(
    quantities: list[int], periods: int, reason: str
) -> None:
    series = _one(_weeks(*quantities))
    assert (series.status, series.method, series.rows) == ("no_forecast", None, ())
    assert (series.reason, series.history_periods) == (reason, periods)
    assert series.error_percent is None and series.error_reason


def test_without_demand_in_the_test_the_error_is_blank_with_a_reason() -> None:
    series = _one(_weeks(*[5] * 6, *[0] * 6))
    assert series.status == "forecast"
    assert series.error_percent is None and series.rows[0].error_percent is None
    assert series.error_reason == (
        "The last 3 weeks had no demand, so there is no error to divide by."
    )


# --- the answer -----------------------------------------------------------------------------------


def test_series_are_apart_and_the_order_of_the_records_does_not_matter() -> None:
    history = [
        *_weeks(*range(1, 21), item="P-2"),
        *_weeks(*[3] * 10, warehouse="WEST"),
        *_weeks("0.1", "0.2", "0.7", *[1] * 9),
        *_weeks("0.3", "0.3", "0.3", *[1] * 9),
    ]
    answer = _run(history, horizon=3)
    assert [(s.item, s.warehouse) for s in answer.series] == [
        ("P-1", "MAIN"),
        ("P-1", "WEST"),
        ("P-2", "MAIN"),
    ]
    assert _run(history[::-1], horizon=3) == answer
    with localcontext() as context:
        context.prec = 5  # the caller's own decimal settings do not reach the answer
        assert _run(history, horizon=3) == answer


def test_numbers_leave_as_text_and_the_measure_is_named() -> None:
    answer = _run(_weeks("0.5", *["1.25"] * 9))

    def refuse(text: str) -> None:
        raise AssertionError(f"float {text}")

    body = json.loads(answer.model_dump_json(), parse_float=refuse)
    assert body["error_measure"] == "backtest_wape_percent"
    assert body["series"][0]["rows"][0]["quantity"] == "1.250"
    assert DemandForecast.model_validate(body) == answer


def test_an_empty_history_is_an_empty_answer() -> None:
    assert _run([]).series == ()


@pytest.mark.parametrize(
    "change",
    [{"quantity": 1.5}, {"quantity": "-1"}, {"quantity": "NaN"}, {"item": ""}, {"date": "soon"}],
)
def test_a_bad_record_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _run([{**_weeks(1)[0], **change}])


@pytest.mark.parametrize("change", [{"horizon": 0}, {"horizon": 105}, {"period": "day"}])
def test_a_bad_question_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _run(_weeks(1), **change)
