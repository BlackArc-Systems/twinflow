import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from twinflow.data.calibration import (
    CalibrationPolicy,
    CalibrationRequest,
    assess_calibration,
    calibration_report,
    calibration_to_dict,
)
from twinflow.data.models import ActualRecord, ForecastRecord
from twinflow.service.app import create_app
from twinflow.service.auth import add_token
from twinflow.service.settings import ServiceSettings

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def _day(number: int) -> datetime:
    return datetime(2026, 1, number, tzinfo=UTC)


def test_calibration_requires_a_mature_site_model_holdout_and_a_paired_baseline() -> None:
    policy = CalibrationPolicy(
        site_id="shop",
        decision_family="rush",
        model_revision="v2",
        policy_revision="test-1",
        training_through=_day(4),
        valid_for_days=7,
        minimum_scored=1,
        minimum_outcome_coverage=1,
        maximum_absolute_bias_days=2,
        maximum_p90_error_days=2,
        minimum_interval_coverage=1,
        minimum_baseline_improvement=0,
    )
    forecast = ForecastRecord(
        "order",
        _day(5),
        _day(8),
        {0.05: _day(6), 0.95: _day(10)},
        baseline_date=_day(11),
        site_id="shop",
        model_revision="v2",
    )
    training_row = ForecastRecord("order", _day(4), _day(10), site_id="shop", model_revision="v2")
    actual = ActualRecord("order", observed_date=_day(7), known_at=_day(8), site_id="shop")
    other_site = ActualRecord("order", observed_date=_day(12), site_id="other")
    cutoff = _day(9)
    qualified = assess_calibration(
        policy,
        [training_row, forecast],
        [actual, other_site],
        evaluation_cutoff=cutoff,
        assessed_at=_day(9),
    )
    assert qualified.status == "awaiting_review"
    assert qualified.scores.scored_count == qualified.scores.baseline_count == 1
    assert qualified.interval_coverage == qualified.outcome_coverage == 1
    assert qualified.valid_until == _day(16)
    assert calibration_to_dict(qualified)["policy"] == policy.model_dump(mode="json")

    expired = assess_calibration(
        policy,
        [forecast],
        [actual],
        evaluation_cutoff=cutoff,
        assessed_at=_day(17),
    )
    assert expired.status == "stale"
    missing = assess_calibration(
        policy,
        [forecast],
        [other_site],
        evaluation_cutoff=cutoff,
        assessed_at=cutoff,
    )
    assert missing.status == "provisional" and "insufficient_mature_outcomes" in missing.reasons
    unsupported = assess_calibration(
        policy,
        [training_row],
        [actual],
        evaluation_cutoff=cutoff,
        assessed_at=cutoff,
    )
    assert unsupported.status == "unsupported"


def test_calibration_retains_exact_report_and_enforces_workspace_scope(tmp_path: Path) -> None:
    source = (EXAMPLES / "data" / "forecast-calibration.json").read_text(encoding="utf-8")
    payload = json.loads(source)
    expected = calibration_report(CalibrationRequest.model_validate_json(source))
    path = "/api/workspace/data/calibrations"
    registry = tmp_path / "tokens.json"
    reader = add_token(registry, caller_id="reader", scopes=["read"], days=None)
    planner = add_token(registry, caller_id="planner", scopes=["read", "plan"], days=None)
    read = {"Authorization": f"Bearer {reader}"}
    plan = {"Authorization": f"Bearer {planner}"}
    with TestClient(
        create_app(
            EXAMPLES,
            workspace_root=tmp_path / "workspace",
            settings=ServiceSettings(tokens_file=registry),
        )
    ) as client:
        assert client.post(path, json=payload, headers=read).status_code == 403
        created = client.post(path, json=payload, headers=plan)
        assert created.status_code == 201, created.text
        assert created.json() == expected
        assert created.json()["assessment"]["status"] == "awaiting_review"
        report_url = f"{path}/{expected['id']}"
        assert client.get(report_url).status_code == 401
        assert client.get(report_url, headers=read).json() == expected
        assert client.get(f"{path}/unknown", headers=read).status_code == 404

        other_family = {
            **payload,
            "policy": {**payload["policy"], "decision_family": "replenishment"},
        }
        assert (
            client.post(path, json=other_family, headers=plan).json()["assessment"]["status"]
            == "unsupported"
        )
        mismatched_outcomes = {
            **payload,
            "actuals": [{**payload["actuals"][0], "decision_family": "replenishment"}],
        }
        assert (
            client.post(path, json=mismatched_outcomes, headers=plan).json()["assessment"]["status"]
            == "provisional"
        )

        expired = {**payload, "assessed_at": "2026-01-17T00:00:00Z"}
        another = client.post(path, json=expired, headers=plan).json()
        assert another["id"] != expected["id"]
        assert another["assessment"]["status"] == "stale"
        assert client.get(report_url, headers=read).json() == expected
        invalid_cutoff = {**payload, "evaluation_cutoff": "2026-01-02T00:00:00Z"}
        assert client.post(path, json=invalid_cutoff, headers=plan).status_code == 422
        invalid_actual = {
            **payload,
            "actuals": [{**payload["actuals"][0], "known_at": "2026-01-01T00:00:00Z"}],
        }
        assert client.post(path, json=invalid_actual, headers=plan).status_code == 422
        row = payload["forecasts"][0]
        alias = {"0.0500000000001": "2026-01-08T00:00:00Z", **row["quantiles"]}
        for quantiles in (alias, dict(reversed(list(alias.items())))):
            invalid_quantiles = {**payload, "forecasts": [{**row, "quantiles": quantiles}]}
            assert client.post(path, json=invalid_quantiles, headers=plan).status_code == 422
