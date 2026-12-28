"""The stock limits of a scheduling policy, from the policy to what the race page says."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from twinflow.extensions.analysis import with_alerts
from twinflow.extensions.project import Project
from twinflow.extensions.race import RaceResult, race
from twinflow.extensions.report import race_report_model
from twinflow.extensions.report_model import race_view_model
from twinflow.extensions.states_model import facts_near
from twinflow.flow import alert_records

QUICK = {"episodes": 6, "seed": 3, "tune_episodes": 2, "top_policies": 1}
POLICIES = ["s_big_s", "lowest_cover"]


@pytest.fixture(scope="module")
def project(shared_project: Callable[..., Path]) -> Project:
    """The project's own file sets one limit, which the policy must not hide."""
    own = {"race": {**QUICK, "baseline": "lowest_cover"}, "alerts": {"high_cover_days": 12}}
    return Project.open(shared_project(own))


@pytest.fixture(scope="module")
def result(project: Project) -> RaceResult:
    return race(project, POLICIES)


def _under(project: Project, **stock: Any) -> Project:
    """The project under a policy that sets these stock limits."""
    policy = {"id": "shop", "version": 1, "alerts": {"stock": stock}}
    return with_alerts(project, alert_records(policy, stock=project.config.alerts).stock)


def _page(result: RaceResult, **stock: Any) -> dict[str, Any]:
    model = race_view_model(result, _under(result.project, **stock))
    model.pop("generated_at")
    return model


def _cautions(result: RaceResult, **stock: Any) -> set[str]:
    return {caution["key"] for caution in _page(result, **stock)["cautions"]}


def test_a_policy_without_stock_limits_leaves_the_project_as_it_is(project: Project) -> None:
    assert _under(project) is project
    assert with_alerts(project, alert_records("default", stock=project.config.alerts).stock) is (
        project
    )


def test_the_low_stock_line_follows_the_policy(result: RaceResult) -> None:
    demand = result.project.facts.demand_rate
    rows = _page(result, low_cover_days=6)["products"]
    assert [row["low_stock"] for row in rows] == [round(6 * demand[row["id"]], 1) for row in rows]


@pytest.mark.parametrize(
    ("setting", "caution", "warns", "silent"),
    [
        ("late_gain_share", "late_gain", 0, 1),
        ("more_stock_ratio", "more_stock", 0, 1e9),
        ("runs_short_share", "runs_short", 0, 1),
        ("end_stock_ratio", "end_stock", 1e9, 0),
        ("touchy_spread", "touchy_tuning", 0, 1e9),
    ],
)
def test_each_caution_follows_the_policy(
    result: RaceResult, setting: str, caution: str, warns: float, silent: float
) -> None:
    assert caution in _cautions(result, **{setting: warns})
    assert caution not in _cautions(result, **{setting: silent})


def test_a_race_under_the_policy_uses_its_days_everywhere(project: Project, tmp_path: Path) -> None:
    """The bands of the state map are fixed when the race runs, so the policy comes first."""
    chosen = _under(project, low_cover_days=1, high_cover_days=2, long_check_days=70)
    raced = race(chosen, POLICIES)
    model = race_report_model(raced)
    assert [level["below"] for level in model["views"]["levels"]] == [1, 2, None]
    assert model["markov"] != race_view_model(race(project, POLICIES), project)["markov"]
    assert model["delta"]["long_check"]["days"] == 70

    raced.write(tmp_path)
    family = facts_near(tmp_path).views["family"]
    assert family.stock is not None
    assert [level.below for level in family.stock.levels] == [1, 2, None]
    stored = json.loads((tmp_path / "scenario.json").read_text())["experiment"]["alerts"]
    assert stored["low_cover_days"] == 1 and len(stored) == 8


def test_the_projects_own_limit_stays_when_the_policy_sets_another(project: Project) -> None:
    limits = _under(project, low_cover_days=5).config.alerts
    assert (limits.low_cover_days, limits.high_cover_days) == (5, 12)
    assert project.config.alerts.low_cover_days == 3
