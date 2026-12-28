"""Honest scoring of dated forecasts against explicit outcome maturity."""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from twinflow.data.models import (
    ActualRecord,
    BacktestReport,
    ForecastRecord,
    IntervalCoverage,
    QuantileCoverage,
)

SECONDS_PER_DAY = 86_400.0


def score_forecasts(
    forecasts: Sequence[ForecastRecord],
    actuals: Sequence[ActualRecord],
    *,
    by_segment: bool = True,
    evaluation_cutoff: datetime | None = None,
) -> BacktestReport:
    """Score matched mature outcomes, retaining missing and censored counts."""
    unique: dict[tuple[str, str, str, datetime, str], ForecastRecord] = {}
    for forecast in forecasts:
        key = (
            forecast.site_id,
            forecast.decision_family,
            forecast.item_id,
            forecast.decision_at,
            forecast.model_revision,
        )
        if len({round(quantile, 12) for quantile in forecast.quantiles}) != len(forecast.quantiles):
            raise ValueError(f"Overlapping quantile levels for evaluation key {key}")
        if key in unique and unique[key] != forecast:
            raise ValueError(f"Conflicting forecasts for evaluation key {key}")
        unique[key] = forecast
    actual_by_id, late = _latest_actuals(actuals, evaluation_cutoff)
    scored = _score(tuple(unique.values()), actual_by_id, late, by_segment, evaluation_cutoff)
    return replace(scored, duplicate_forecast_count=len(forecasts) - len(unique))


def _latest_actuals(
    actuals: Sequence[ActualRecord], cutoff: datetime | None
) -> tuple[dict[tuple[str, str, str], ActualRecord], set[tuple[str, str, str]]]:
    revisions: dict[tuple[str, str, str], dict[datetime | None, ActualRecord]] = defaultdict(dict)
    late = set()
    if cutoff is not None and cutoff.utcoffset() is None:
        raise ValueError("Forecast evaluation cutoff must include a timezone")
    for actual in actuals:
        if actual.observed_date is not None and actual.censored_at is not None:
            raise ValueError(f"Outcome for {actual.item_id} cannot be both observed and censored")
        outcome = actual.observed_date or actual.censored_at
        if outcome is not None and actual.known_at is not None and actual.known_at < outcome:
            raise ValueError(f"Outcome for {actual.item_id} cannot be known before it occurs")
        known_at = actual.known_at or outcome
        key = (actual.site_id, actual.decision_family, actual.item_id)
        if cutoff is not None and (
            (known_at is not None and known_at > cutoff)
            or (outcome is not None and outcome > cutoff)
        ):
            late.add(key)
            continue
        rows = revisions[key]
        if known_at in rows and rows[known_at] != actual:
            raise ValueError(f"Conflicting outcome revisions for item {actual.item_id}")
        rows[known_at] = actual
    return {
        key: rows[max((date for date in rows if date is not None), default=None)]
        for key, rows in revisions.items()
    }, late


def _score(
    forecasts: Sequence[ForecastRecord],
    actual_by_id: dict[tuple[str, str, str], ActualRecord],
    late: set[tuple[str, str, str]],
    by_segment: bool,
    evaluation_cutoff: datetime | None,
) -> BacktestReport:
    signed_errors: list[float] = []
    baseline_errors: list[float] = []
    paired_forecast_errors: list[float] = []
    coverage_counts: dict[float, list[int]] = defaultdict(lambda: [0, 0])
    interval_counts: dict[tuple[float, float], list[int]] = defaultdict(lambda: [0, 0])
    matched = 0
    missing = 0
    censored = 0
    ineligible = 0
    post_cutoff = 0
    for forecast in forecasts:
        if evaluation_cutoff is not None and forecast.decision_at > evaluation_cutoff:
            ineligible += 1
            continue
        key = (forecast.site_id, forecast.decision_family, forecast.item_id)
        actual = actual_by_id.get(key)
        if actual is None or (actual.observed_date is None and actual.censored_at is None):
            missing += 1
            post_cutoff += key in late
            continue
        outcome = actual.observed_date or actual.censored_at
        if outcome is not None and outcome < forecast.decision_at:
            ineligible += 1
            continue
        matched += 1
        if actual.observed_date is None:
            censored += 1
            continue
        error = (forecast.point_date - actual.observed_date).total_seconds() / SECONDS_PER_DAY
        signed_errors.append(error)
        if forecast.baseline_date is not None:
            baseline_errors.append(
                abs((forecast.baseline_date - actual.observed_date).total_seconds())
                / SECONDS_PER_DAY
            )
            paired_forecast_errors.append(abs(error))
        for quantile, predicted_date in forecast.quantiles.items():
            counts = coverage_counts[quantile]
            counts[1] += 1
            counts[0] += actual.observed_date <= predicted_date
        quantiles = {round(key, 12): date for key, date in forecast.quantiles.items()}
        for lower, start in quantiles.items():
            if not 0 < lower < 0.5:
                continue
            upper = round(1 - lower, 12)
            end = quantiles.get(upper)
            if end is not None:
                counts = interval_counts[lower, upper]
                counts[1] += 1
                counts[0] += start <= actual.observed_date <= end
    baseline_mean = statistics.fmean(baseline_errors) if baseline_errors else None
    paired_mean = statistics.fmean(paired_forecast_errors) if paired_forecast_errors else None
    improvement = None
    if baseline_mean is not None and paired_mean is not None and baseline_mean > 0:
        improvement = (baseline_mean - paired_mean) / baseline_mean
    segments: dict[str, BacktestReport] = {}
    if by_segment:
        groups: dict[str, list[ForecastRecord]] = defaultdict(list)
        for forecast in forecasts:
            groups[forecast.segment].append(forecast)
        if len(groups) > 1 or (groups and next(iter(groups)) != "all"):
            segments = {
                name: _score(group, actual_by_id, late, False, evaluation_cutoff)
                for name, group in sorted(groups.items())
            }
    absolute_errors = [abs(error) for error in signed_errors]
    p90 = None
    if len(absolute_errors) == 1:
        p90 = absolute_errors[0]
    elif absolute_errors:
        p90 = statistics.quantiles(absolute_errors, n=10, method="inclusive")[-1]
    return BacktestReport(
        forecast_count=len(forecasts),
        matched_count=matched,
        scored_count=len(absolute_errors),
        missing_count=missing,
        censored_count=censored,
        mean_absolute_error_days=statistics.fmean(absolute_errors) if absolute_errors else None,
        median_absolute_error_days=statistics.median(absolute_errors) if absolute_errors else None,
        quantile_coverage=tuple(
            QuantileCoverage(quantile, counts[0], counts[1])
            for quantile, counts in sorted(coverage_counts.items())
        ),
        baseline_count=len(baseline_errors),
        baseline_mean_absolute_error_days=baseline_mean,
        baseline_improvement_fraction=improvement,
        segments=segments,
        evaluation_cutoff=evaluation_cutoff,
        ineligible_count=ineligible,
        mean_signed_error_days=statistics.fmean(signed_errors) if signed_errors else None,
        p90_absolute_error_days=p90,
        post_cutoff_count=post_cutoff,
        interval_coverage=tuple(
            IntervalCoverage(lower, upper, counts[0], counts[1])
            for (lower, upper), counts in sorted(interval_counts.items())
        ),
    )


def backtest_to_dict(report: BacktestReport) -> dict[str, object]:
    """Convert a report to a JSON-ready dictionary."""
    return {
        "forecast_count": report.forecast_count,
        "matched_count": report.matched_count,
        "scored_count": report.scored_count,
        "missing_count": report.missing_count,
        "censored_count": report.censored_count,
        "mean_absolute_error_days": report.mean_absolute_error_days,
        "median_absolute_error_days": report.median_absolute_error_days,
        "p90_absolute_error_days": report.p90_absolute_error_days,
        "mean_signed_error_days": report.mean_signed_error_days,
        "evaluation_cutoff": (
            report.evaluation_cutoff.isoformat() if report.evaluation_cutoff is not None else None
        ),
        "ineligible_count": report.ineligible_count,
        "post_cutoff_count": report.post_cutoff_count,
        "duplicate_forecast_count": report.duplicate_forecast_count,
        "interval_coverage": [
            {
                "lower": item.lower,
                "upper": item.upper,
                "covered": item.covered,
                "count": item.count,
                "empirical_coverage": item.covered / item.count,
            }
            for item in report.interval_coverage
        ],
        "quantile_coverage": [
            {
                "quantile": item.quantile,
                "covered": item.covered,
                "count": item.count,
                "empirical_coverage": item.empirical_coverage,
            }
            for item in report.quantile_coverage
        ],
        "baseline_count": report.baseline_count,
        "baseline_mean_absolute_error_days": report.baseline_mean_absolute_error_days,
        "baseline_improvement_fraction": report.baseline_improvement_fraction,
        "segments": {name: backtest_to_dict(item) for name, item in report.segments.items()},
    }
