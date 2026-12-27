"""`StockAlertSettings`: the stock and report thresholds a planner may change.

One record holds each threshold once. The defaults are the numbers the code always used, and
every setting is shown here to change what a planner sees.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from twinflow.extensions import analysis
from twinflow.extensions.project import Project
from twinflow.extensions.race import RaceResult, race
from twinflow.extensions.report import race_report_model
from twinflow.extensions.report_model import horizon_check, race_view_model
from twinflow.extensions.stock_alerts import StockAlertSettings

QUICK = {"episodes": 6, "seed": 3, "tune_episodes": 2, "top_policies": 1}
Raced = tuple[Project, RaceResult]


@pytest.fixture(scope="module")
def raced(shared_project: Callable[..., Path]) -> Raced:
    """A quick race the baseline does not win, so the report has something to caution about."""
    project = Project.open(shared_project({"race": {**QUICK, "baseline": "lowest_cover"}}))
    return project, race(project, ["s_big_s", "lowest_cover"])


def _model(raced: Raced, **changes: Any) -> dict[str, Any]:
    project, result = raced
    return race_view_model(result, project, alerts=StockAlertSettings(**changes))


def _cautions(raced: Raced, **changes: Any) -> set[str]:
    return {caution["key"] for caution in _model(raced, **changes)["cautions"]}


def test_defaults_are_the_numbers_used_before() -> None:
    assert dataclasses.asdict(StockAlertSettings()) == {
        "low_cover_days": 3.0,
        "high_cover_days": 10.0,
        "long_check_days": 180,
        "touchy_spread": 0.25,
        "late_gain_share": 0.75,
        "more_stock_ratio": 1.5,
        "runs_short_share": 0.10,
        "end_stock_ratio": 0.7,
    }


def test_the_record_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        StockAlertSettings().low_cover_days = 1.0  # type: ignore[misc]


@pytest.mark.parametrize("low, high", [(0.0, 10.0), (10.0, 10.0), (12.0, 10.0)])
def test_low_cover_must_be_above_zero_and_below_high_cover(low: float, high: float) -> None:
    with pytest.raises(ValueError, match="low_cover_days"):
        StockAlertSettings(low_cover_days=low, high_cover_days=high)


def test_the_long_check_needs_at_least_one_day() -> None:
    with pytest.raises(ValueError, match="long_check_days"):
        StockAlertSettings(long_check_days=0)


def test_cover_bands_follow_both_cover_settings() -> None:
    cover = np.array([2.0, 5.0, 12.0])
    assert analysis.cover_levels(cover).tolist() == [0, 1, 2]
    assert analysis.cover_levels(cover, StockAlertSettings(low_cover_days=6)).tolist() == [0, 0, 2]
    tall = StockAlertSettings(high_cover_days=20)
    assert analysis.cover_levels(cover, tall).tolist() == [0, 1, 1]


def test_the_bucketed_view_follows_the_cover_settings() -> None:
    assert analysis.bucketed_view() == analysis.BUCKETED
    view = analysis.bucketed_view(StockAlertSettings(low_cover_days=5, high_cover_days=20))
    assert view.stock is not None
    assert [level.below for level in view.stock.levels] == [5, 20, None]


def test_the_inventory_grid_uses_the_cover_settings(raced: Raced) -> None:
    project, _ = raced
    moves = analysis.run_episodes(project, "lowest_cover", 1, 0)[0]
    never_low = StockAlertSettings(low_cover_days=1e-9, high_cover_days=2e-9)
    before = np.array(analysis.inventory_grid(project, moves).data[1].z)
    after = np.array(analysis.inventory_grid(project, moves, never_low).data[1].z)
    assert after.sum() > before.sum()


def test_low_stock_line_follows_low_cover_days(raced: Raced) -> None:
    project, _ = raced
    for days in (3.0, 6.0):
        rows = _model(raced, low_cover_days=days)["products"]
        expected = [round(days * project.facts.demand_rate[row["id"]], 1) for row in rows]
        assert [row["low_stock"] for row in rows] == expected


def test_long_check_days_sets_the_length_of_the_check(raced: Raced) -> None:
    project, result = raced
    longer = StockAlertSettings(long_check_days=70)
    check = horizon_check(project, result, alerts=longer)
    assert check is not None and check["days"] == 70
    named = horizon_check(project, result, days=65, alerts=longer)
    assert named is not None and named["days"] == 65
    assert race_report_model(result, alerts=longer)["delta"]["long_check"]["days"] == 70


def test_touchy_spread_decides_when_tuning_is_touchy(raced: Raced) -> None:
    def touchy(spread: float) -> bool:
        return any(row["touchy"] for row in _model(raced, touchy_spread=spread)["tuning"])

    assert touchy(0.0) and not touchy(1e9)


@pytest.mark.parametrize(
    "setting, caution, warns, silent",
    [
        ("late_gain_share", "late_gain", 0.0, 1.0),
        ("more_stock_ratio", "more_stock", 0.0, 1e9),
        ("runs_short_share", "runs_short", -1.0, 1.0),
        ("end_stock_ratio", "end_stock", 1e9, 0.0),
    ],
)
def test_each_caution_follows_its_setting(
    raced: Raced, setting: str, caution: str, warns: float, silent: float
) -> None:
    assert caution in _cautions(raced, **{setting: warns})
    assert caution not in _cautions(raced, **{setting: silent})
