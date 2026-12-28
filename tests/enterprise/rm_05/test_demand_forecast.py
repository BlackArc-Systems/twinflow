from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from twinflow.data.demand_forecast import DemandForecastRequest, DemandOverride, forecast_demand
from twinflow.service.app import create_app

FIXTURE = Path(__file__).resolve().parents[3] / "examples" / "data" / "demand-forecast.json"


def test_demand_forecast_reconciles_all_levels_and_freezes_the_holdout() -> None:
    request = DemandForecastRequest.model_validate_json(FIXTURE.read_bytes())
    result = forecast_demand(request)
    reversed_series = request.model_copy(update={"series": tuple(reversed(request.series))})
    assert result == forecast_demand(reversed_series)
    forecasts = {row["site_id"]: row for row in result["series"]}
    assert forecasts["north"]["forecast"][0] == 30
    assert forecasts["north"]["model_forecast"][0] == 20
    assert forecasts["north"]["holdout"]["candidate_mae"] == 0
    assert forecasts["north"]["holdout"]["naive_mae"] > 0
    rolling = forecasts["north"]["holdout"]["rolling"]
    assert rolling["origins"] == 7 and rolling["wape"] == 0 and rolling["naive_wape"] > 0
    assert forecasts["north"]["overrides"][0]["owner"] == "fixture-planner"
    totals = {(row["level"], row["group"]): row["forecast"][0] for row in result["totals"]}
    assert totals == {
        ("network", None): 40,
        ("site", "north"): 30,
        ("site", "south"): 10,
        ("item", "spring"): 40,
    }


def test_intermittent_demand_keeps_units_separate_and_refuses_conflicting_overrides() -> None:
    request = DemandForecastRequest.model_validate(
        {
            "revision": "sparse",
            "history_through": "2026-12-20",
            "horizon_days": 1,
            "method": "intermittent",
            "series": [
                {"site_id": "north", "item_id": "parts", "unit": "each", "history": [0, 0, 9, 0]},
                {"site_id": "north", "item_id": "feed", "unit": "kg", "history": [0, 0, 0, 0]},
            ],
        }
    )
    result = forecast_demand(request)
    totals = {
        row["unit"]: row["forecast"][0] for row in result["totals"] if row["level"] == "network"
    }
    assert totals == {"each": pytest.approx(2.85), "kg": 0}
    override = DemandOverride.model_validate(
        {
            "site_id": "north",
            "item_id": "parts",
            "day": "2026-12-21",
            "quantity": 5,
            "owner": "planner",
            "reason": "open order",
        }
    )
    with pytest.raises(ValueError, match="one override"):
        forecast_demand(request.model_copy(update={"overrides": (override, override)}))


def test_demand_forecast_api_preserves_revision_and_exact_replay_after_restart(
    tmp_path: Path,
) -> None:
    examples = FIXTURE.parents[1]
    request = DemandForecastRequest.model_validate_json(FIXTURE.read_bytes())
    endpoint = "/api/workspace/data/demand-forecasts"
    with TestClient(create_app(examples, workspace_root=tmp_path)) as client:
        posted = client.post(endpoint, json=request.model_dump(mode="json"))
        assert posted.status_code == 201, posted.text
        record = posted.json()
        reversed_request = request.model_copy(update={"series": tuple(reversed(request.series))})
        assert client.post(endpoint, json=reversed_request.model_dump(mode="json")).json() == record
    with TestClient(create_app(examples, workspace_root=tmp_path)) as client:
        exact = client.get(f"{endpoint}/{record['id']}")
        assert exact.json() == record
        replay = client.post(endpoint, json=exact.json()["request"])
        assert replay.json() == record
        assert client.get(f"{endpoint}/absent").status_code == 404
