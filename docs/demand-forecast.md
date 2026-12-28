# Demand forecast

`forecast_demand` says how much of each item each warehouse will need in the coming weeks or
months. It is one pure function in `twinflow.adapters`: it reads no clock, writes nothing and
draws no random number. The same history gives the same answer in any order.

```python
from twinflow.adapters import forecast_demand

answer = forecast_demand(
    [
        {"item": "P-100", "warehouse": "MAIN", "date": "2026-12-02", "quantity": "40"},
        {"item": "P-100", "warehouse": "MAIN", "date": "2026-12-09", "quantity": "44"},
    ],
    as_of="2026-12-24",
    period="week",
    horizon=8,
)
answer.model_dump(mode="json")
```

## Input

| Field | Meaning |
|---|---|
| `item`, `warehouse` | Text. Each pair is one series. The item can be a part or a finished item. |
| `date` | The day of the demand, in plant time |
| `quantity` | A decimal string or `Decimal`, 0 or more, at most 6 decimal places. A float is refused. |
| `as_of` | The date to forecast from |
| `period` | `week` (Monday to Sunday) or `month` (calendar month) |
| `horizon` | Number of periods to forecast, 1 to 104 |

Use one unit per item. The function adds quantities up and does not convert units.

## History

- Demand is added up per period. A period without demand counts as zero, from the first demand on.
- The running period, the one that holds `as_of`, is not history. It is the first forecast row,
  for the whole period.
- At most the newest 520 periods count.
- A forecast needs 8 full periods from the first demand, and demand in 2 of them. With less, the
  series has the status `no_forecast`, a reason and no rows.

## Methods

Simplest first. On a tie the earlier one wins.

| Method | Forecast | Tried when |
|---|---|---|
| `naive` | The last period again | Always |
| `seasonal_naive` | The same period of the last year again | A year (52 weeks or 12 months) lies before the test |
| `moving_average` | The mean of the last 4 weeks or 3 months | Always |
| `exponential_smoothing` | A level that moves by 0.2 of the difference each period | Always |
| `croston_sba` | Smoothed size over smoothed interval of demands (0.1 each), times 0.95 | Demand before the test is lumpy: on average 1.32 or more periods per demand |

To add a method, write one function and add one line to `METHODS` in
`src/twinflow/adapters/demand_forecast.py`.

## Choice

The last quarter of the history is the test, at most 26 periods. At the start of each test period
every method forecasts up to `horizon` periods ahead, from the periods before it only. The method
with the lowest sum of squared errors wins. `reason` says so, and says why a method was not tried.

The choice uses squared errors, not absolute errors. When most periods have no demand, a forecast
of zero has a low absolute error, but nobody could buy by it.

## Error

`error_percent` is the WAPE of the chosen method in that test: the sum of absolute errors divided
by the sum of actuals, times 100. The answer names it: `error_measure` is `backtest_wape_percent`.
Another method can have a lower WAPE, because the choice uses squared errors. For lumpy demand a
WAPE above 100 is normal.

It is empty, never 0, when there is no forecast or when the test had no demand. `error_reason`
says which.

## Limits

- An item without demand in the whole test usually gets a forecast of 0. The test cannot tell a
  stopped item from a very slow one. Look for an empty `error_percent`.
- There is no trend method. A forecast follows steady growth late.
- Smoothing factors are fixed. They are not fitted per item.
- The forecast is total demand. It does not subtract open orders or stock.
