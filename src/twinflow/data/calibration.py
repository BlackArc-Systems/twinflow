"""Evaluate a site and model release against an explicit holdout policy."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from twinflow.data.backtest import backtest_to_dict, score_forecasts
from twinflow.data.models import ActualRecord, BacktestReport, ForecastRecord

CalibrationStatus = Literal["unsupported", "provisional", "stale", "awaiting_review"]
CALIBRATION_REPORT_VERSION = "twinflow.calibration/1"
_Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
_Timestamp = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
_Quantile = Annotated[float, Field(gt=0, lt=1, allow_inf_nan=False)]


class CalibrationPolicy(BaseModel):
    """Operator criteria for one model revision and a defined site and decision family."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    site_id: _Identifier
    decision_family: _Identifier
    model_revision: _Identifier
    policy_revision: _Identifier
    training_through: _Timestamp
    valid_for_days: int = Field(ge=1, le=3650)
    minimum_scored: int = Field(ge=1)
    minimum_outcome_coverage: float = Field(ge=0, le=1, allow_inf_nan=False)
    maximum_absolute_bias_days: float = Field(ge=0, allow_inf_nan=False)
    maximum_p90_error_days: float = Field(ge=0, allow_inf_nan=False)
    minimum_interval_coverage: float = Field(ge=0, le=1, allow_inf_nan=False)
    lower_interval_quantile: float = Field(gt=0, lt=0.5, allow_inf_nan=False, default=0.05)
    minimum_baseline_improvement: float | None = Field(default=None, le=1, allow_inf_nan=False)


class HoldoutForecast(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    site_id: _Identifier
    model_revision: _Identifier
    decision_family: _Identifier
    item_id: _Identifier
    decision_at: _Timestamp
    point_date: _Timestamp
    quantiles: dict[_Quantile, _Timestamp] = Field(default_factory=dict, max_length=101)
    segment: _Identifier = "all"
    baseline_date: _Timestamp | None = None


class HoldoutActual(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    site_id: _Identifier
    decision_family: _Identifier
    item_id: _Identifier
    observed_date: _Timestamp | None = None
    censored_at: _Timestamp | None = None
    known_at: _Timestamp | None = None


class CalibrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    policy: CalibrationPolicy
    evaluation_cutoff: _Timestamp
    assessed_at: _Timestamp
    forecasts: tuple[HoldoutForecast, ...] = Field(max_length=10_000)
    actuals: tuple[HoldoutActual, ...] = Field(max_length=10_000)


def calibration_report(request: CalibrationRequest) -> dict[str, object]:
    """Build exact report evidence from normalized, versioned holdout inputs."""
    assessment = assess_calibration(
        request.policy,
        [ForecastRecord(**row.model_dump()) for row in request.forecasts],
        [ActualRecord(**row.model_dump()) for row in request.actuals],
        evaluation_cutoff=request.evaluation_cutoff,
        assessed_at=request.assessed_at,
    )
    body = {
        "schema_version": CALIBRATION_REPORT_VERSION,
        "inputs": request.model_dump(mode="json"),
    }
    fingerprint = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()
    return {**body, "id": f"cal-{fingerprint}", "assessment": calibration_to_dict(assessment)}


@dataclass(frozen=True)
class CalibrationAssessment:
    status: CalibrationStatus
    reasons: tuple[str, ...]
    assessed_at: datetime
    valid_until: datetime
    policy: CalibrationPolicy
    scores: BacktestReport
    outcome_coverage: float
    interval_coverage: float | None


def assess_calibration(
    policy: CalibrationPolicy,
    forecasts: Sequence[ForecastRecord],
    actuals: Sequence[ActualRecord],
    *,
    evaluation_cutoff: datetime,
    assessed_at: datetime,
) -> CalibrationAssessment:
    """Evaluate post-training forecasts only and reserve approval for human review."""
    if evaluation_cutoff.utcoffset() is None or assessed_at.utcoffset() is None:
        raise ValueError("Calibration times must include a timezone")
    if not policy.training_through < evaluation_cutoff <= assessed_at:
        raise ValueError("Calibration requires training cutoff before evaluation and assessment")
    holdout = [
        replace(forecast, decision_family=policy.decision_family)
        for forecast in forecasts
        if forecast.site_id == policy.site_id
        and forecast.model_revision == policy.model_revision
        and forecast.decision_family in ("", policy.decision_family)
        and policy.training_through < forecast.decision_at <= evaluation_cutoff
    ]
    items = {forecast.item_id for forecast in holdout}
    outcomes = [
        replace(actual, decision_family=policy.decision_family)
        for actual in actuals
        if actual.site_id == policy.site_id
        and actual.decision_family in ("", policy.decision_family)
        and actual.item_id in items
    ]
    scores = score_forecasts(holdout, outcomes, evaluation_cutoff=evaluation_cutoff)
    outcome_coverage = scores.scored_count / scores.forecast_count if scores.forecast_count else 0
    interval = next(
        (
            row
            for row in scores.interval_coverage
            if row.lower == round(policy.lower_interval_quantile, 12)
        ),
        None,
    )
    interval_coverage = interval.covered / interval.count if interval is not None else None
    valid_until = evaluation_cutoff + timedelta(days=policy.valid_for_days)
    reasons = []
    if scores.scored_count < policy.minimum_scored:
        reasons.append("insufficient_mature_outcomes")
    if outcome_coverage < policy.minimum_outcome_coverage:
        reasons.append("outcome_coverage_below_policy")
    if (
        scores.mean_signed_error_days is None
        or abs(scores.mean_signed_error_days) > policy.maximum_absolute_bias_days
    ):
        reasons.append("bias_above_policy_or_unmeasured")
    if (
        scores.p90_absolute_error_days is None
        or scores.p90_absolute_error_days > policy.maximum_p90_error_days
    ):
        reasons.append("tail_error_above_policy_or_unmeasured")
    if (
        interval_coverage is None
        or interval_coverage < policy.minimum_interval_coverage
        or interval is None
        or interval.count / max(scores.forecast_count, 1) < policy.minimum_outcome_coverage
    ):
        reasons.append("interval_coverage_below_policy_or_unmeasured")
    if policy.minimum_baseline_improvement is not None and (
        scores.baseline_improvement_fraction is None
        or scores.baseline_improvement_fraction < policy.minimum_baseline_improvement
        or scores.baseline_count / max(scores.forecast_count, 1) < policy.minimum_outcome_coverage
    ):
        reasons.append("paired_baseline_below_policy_or_unmeasured")
    status: CalibrationStatus
    if not holdout:
        reasons.insert(0, "no_forecasts_for_site_model_and_holdout")
        status = "unsupported"
    elif assessed_at > valid_until:
        reasons.insert(0, "calibration_expired")
        status = "stale"
    elif reasons:
        status = "provisional"
    else:
        status = "awaiting_review"
    return CalibrationAssessment(
        status,
        tuple(reasons),
        assessed_at,
        valid_until,
        policy,
        scores,
        outcome_coverage,
        interval_coverage,
    )


def calibration_to_dict(assessment: CalibrationAssessment) -> dict[str, object]:
    return {
        "status": assessment.status,
        "reasons": list(assessment.reasons),
        "assessed_at": assessment.assessed_at.isoformat(),
        "valid_until": assessment.valid_until.isoformat(),
        "policy": assessment.policy.model_dump(mode="json"),
        "outcome_coverage": assessment.outcome_coverage,
        "interval_coverage": assessment.interval_coverage,
        "scores": backtest_to_dict(assessment.scores),
    }
