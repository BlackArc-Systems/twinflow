"""Versioned daily demand forecasts with auditable overrides and bottom-up totals."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from datetime import date, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from twinflow.adapters.forecast import FORECASTERS

_Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
_Quantity = Annotated[float, Field(ge=0, le=1e15, allow_inf_nan=False)]
DEMAND_FORECAST_SCHEMA_VERSION = "twinflow.demand-forecast/1"


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DemandSeries(_Contract):
    site_id: _Identifier
    item_id: _Identifier
    unit: _Identifier
    history: tuple[_Quantity, ...] = Field(min_length=1, max_length=3660)


class DemandOverride(_Contract):
    site_id: _Identifier
    item_id: _Identifier
    day: date
    quantity: _Quantity
    owner: _Identifier
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class DemandForecastRequest(_Contract):
    revision: _Identifier
    history_through: date
    horizon_days: int = Field(ge=1, le=365)
    method: Literal["naive", "moving_average", "seasonal_naive", "intermittent"] = "naive"
    holdout_days: int = Field(default=0, ge=0, le=365)
    rolling_origins: int = Field(default=0, ge=0, le=12)
    series: tuple[DemandSeries, ...] = Field(min_length=1, max_length=1000)
    overrides: tuple[DemandOverride, ...] = Field(default=(), max_length=1000)


def forecast_demand(request: DemandForecastRequest) -> dict[str, object]:
    """Forecast site/item series, reconcile by unit, and retain out-of-sample errors."""
    series = {(item.site_id, item.item_id): item for item in request.series}
    if len(series) != len(request.series):
        raise ValueError("Supply one demand series per site and item")
    if request.rolling_origins > request.holdout_days:
        raise ValueError("Rolling origins must fit within the holdout period")
    if request.history_through > date.max - timedelta(
        days=request.horizon_days
    ) or request.history_through < date.min + timedelta(
        days=max(len(row.history) for row in series.values()) - 1
    ):
        raise ValueError("The demand history or horizon falls outside the supported calendar")
    days = tuple(
        request.history_through + timedelta(days=step)
        for step in range(1, request.horizon_days + 1)
    )
    overrides: dict[tuple[str, str], dict[date, DemandOverride]] = defaultdict(dict)
    for override in request.overrides:
        key = (override.site_id, override.item_id)
        if key not in series or override.day not in days:
            raise ValueError("An override must name an existing series and future forecast day")
        if override.day in overrides[key]:
            raise ValueError("Supply one override per site, item and forecast day")
        overrides[key][override.day] = override
    leaves = []
    totals: dict[tuple[str, str, str], list[list[float]]] = defaultdict(lambda: [[] for _ in days])
    for key, item in sorted(series.items()):
        estimator = FORECASTERS.create(request.method)
        estimator.fit(item.history)
        estimate = estimator.predict(len(days))
        replacement = overrides.get(key, {})
        final = [
            replacement[day].quantity if day in replacement else value
            for day, value in zip(days, estimate, strict=True)
        ]
        score = _holdout_score(item, request.method, request.holdout_days, request.rolling_origins)
        leaves.append(
            {
                "site_id": item.site_id,
                "item_id": item.item_id,
                "unit": item.unit,
                "model_forecast": estimate,
                "forecast": final,
                "overrides": [
                    replacement[day].model_dump(mode="json") for day in sorted(replacement)
                ],
                "holdout": score,
            }
        )
        for level, group in (("network", ""), ("site", item.site_id), ("item", item.item_id)):
            buckets = totals[level, group, item.unit]
            for bucket, quantity in zip(buckets, final, strict=True):
                bucket.append(quantity)
    normalized = {
        **request.model_dump(mode="json", exclude={"series", "overrides"}),
        "series": [item.model_dump(mode="json") for _, item in sorted(series.items())],
        "overrides": [
            selected[day].model_dump(mode="json")
            for _, selected in sorted(overrides.items())
            for day in sorted(selected)
        ],
    }
    canonical = json.dumps(
        {"schema_version": DEMAND_FORECAST_SCHEMA_VERSION, "request": normalized},
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "schema_version": DEMAND_FORECAST_SCHEMA_VERSION,
        "input_sha256": hashlib.sha256(canonical.encode()).hexdigest(),
        "revision": request.revision,
        "method": request.method,
        "history_through": request.history_through.isoformat(),
        "request": normalized,
        "days": [day.isoformat() for day in days],
        "series": leaves,
        "totals": [
            {
                "level": level,
                "group": group or None,
                "unit": unit,
                "forecast": [math.fsum(bucket) for bucket in buckets],
            }
            for (level, group, unit), buckets in sorted(totals.items())
        ],
    }


def _holdout_score(
    item: DemandSeries, method: str, periods: int, rolling_origins: int
) -> dict[str, object] | None:
    if not periods:
        return None
    train = item.history[:-periods]
    actuals = item.history[-periods:]
    if not train:
        raise ValueError(
            f"Leave training observations before the holdout for {item.site_id}/{item.item_id}"
        )
    candidate = FORECASTERS.create(method)
    baseline = FORECASTERS.create("naive")
    candidate.fit(train)
    baseline.fit(train)

    def mae(prediction: list[float]) -> float:
        return (
            math.fsum(
                abs(predicted - actual)
                for predicted, actual in zip(prediction, actuals, strict=True)
            )
            / periods
        )

    return {
        "days": periods,
        "candidate_mae": mae(candidate.predict(periods)),
        "naive_mae": mae(baseline.predict(periods)),
        "rolling": _rolling_score(item.history, method, periods, rolling_origins)
        if rolling_origins
        else None,
    }


def _rolling_score(
    history: tuple[float, ...], method: str, periods: int, origins: int
) -> dict[str, float | int | None]:
    """Score one-day predictions at evenly spaced origins, with no future observations."""
    start = len(history) - periods
    indexes = [start + i * (periods - 1) // max(origins - 1, 1) for i in range(origins)]
    errors = []
    naive_errors = []
    observed = []
    model = FORECASTERS.create(method)
    baseline = FORECASTERS.create("naive")
    for index in indexes:
        train = history[:index]
        actual = history[index]
        model.fit(train)
        baseline.fit(train)
        errors.append(model.predict(1)[0] - actual)
        naive_errors.append(baseline.predict(1)[0] - actual)
        observed.append(actual)
    absolute_error = math.fsum(map(abs, errors))
    naive_absolute_error = math.fsum(map(abs, naive_errors))
    quantity = math.fsum(observed)
    return {
        "origins": origins,
        "bias": math.fsum(errors) / origins,
        "mae": absolute_error / origins,
        "naive_mae": naive_absolute_error / origins,
        "wape": absolute_error / quantity if quantity > 0 else None,
        "naive_wape": naive_absolute_error / quantity if quantity > 0 else None,
    }
