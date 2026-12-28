"""`experiment.alerts`: a project file sets the stock and report thresholds.

The keys are checked like every other key. The race report, the family view and the state
map of a finished run all follow the project's values; an `alerts` argument still wins.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from twinflow.extensions.analysis import inventory_grid
from twinflow.extensions.project import DEFAULTS, Project, read_config
from twinflow.extensions.race import race
from twinflow.extensions.report import race_report_model
from twinflow.extensions.report_model import race_view_model
from twinflow.extensions.states_model import facts_near
from twinflow.extensions.stock_alerts import DEFAULT_ALERTS, StockAlertSettings
from twinflow.state.groups import GroupedView

MakeProject = Callable[..., Path]
QUICK = {"episodes": 4, "seed": 3, "tune_episodes": 2, "top_policies": 1}
WIDER = {"low_cover_days": 5, "high_cover_days": 20}


def _read(alerts: Any) -> tuple[StockAlertSettings, list[Any]]:
    config, problems = read_config({"alerts": alerts}, Path("x.twin.yaml"))
    return config.alerts, problems


def _bounds(view: Any) -> list[float | None]:
    assert isinstance(view, GroupedView) and view.stock is not None
    return [level.below for level in view.stock.levels]


def test_every_field_of_the_record_is_a_key_with_the_records_default() -> None:
    keys = {s.key: s.default for s in DEFAULTS if s.key.startswith("experiment.alerts.")}
    record = dataclasses.asdict(DEFAULT_ALERTS)
    assert keys == {f"experiment.alerts.{name}": value for name, value in record.items()}
    assert _read({}) == (DEFAULT_ALERTS, [])


def test_every_key_is_read_from_the_project_file() -> None:
    chosen = {
        "low_cover_days": 4.0,
        "high_cover_days": 12.0,
        "long_check_days": 90,
        "touchy_spread": 0.3,
        "late_gain_share": 0.6,
        "more_stock_ratio": 2.0,
        "runs_short_share": 0.2,
        "end_stock_ratio": 0.5,
    }
    assert _read(chosen) == (StockAlertSettings(**chosen), [])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("alerts", "field", "words"),
    [
        ({"low_cover_day": 4}, "experiment.alerts.low_cover_day", "low_cover_days"),
        ({"low_cover_days": 0}, "experiment.alerts.low_cover_days", "at least"),
        ({"low_cover_days": 12}, "experiment.alerts.low_cover_days", "below"),
        ({"high_cover_days": 2}, "experiment.alerts.low_cover_days", "below"),
        ({"long_check_days": 0.5}, "experiment.alerts.long_check_days", "whole number"),
        ({"late_gain_share": 2}, "experiment.alerts.late_gain_share", "between 0 and 1"),
        (5, "experiment.alerts", "alerts:"),
    ],
)
def test_a_bad_key_is_a_plain_problem_and_the_defaults_stay(
    alerts: Any, field: str, words: str
) -> None:
    settings, (problem,) = _read(alerts)
    assert problem.field == field and problem.kind == "config"
    assert words in problem.message + " " + problem.fix
    assert settings == DEFAULT_ALERTS


def test_the_family_view_follows_the_project(make_project: MakeProject) -> None:
    project = Project.open(make_project({"alerts": WIDER}))
    assert project.problems == ()
    assert _bounds(project.view("family")) == [5.0, 20.0, None]


def test_the_reports_and_the_state_map_follow_the_project(
    make_project: MakeProject, tmp_path: Path
) -> None:
    project = Project.open(make_project({"race": QUICK, "alerts": WIDER}))
    result = race(project, ["lowest_cover"])
    mine = StockAlertSettings(low_cover_days=5, high_cover_days=20)

    def low_stock(model: dict[str, Any]) -> list[float]:
        return [product["low_stock"] for product in model["products"]]

    own = low_stock(race_view_model(result, project))
    assert own == low_stock(race_view_model(result, project, alerts=mine))
    assert own == low_stock(race_report_model(result, long_check=False))
    assert own != low_stock(race_view_model(result, project, alerts=DEFAULT_ALERTS))

    moves = next(iter(result.kept.values())).episodes()
    _, first = next(iter(moves))
    grids = [json.loads(inventory_grid(project, first, a).to_json()) for a in (None, mine)]
    assert grids[0]["data"][1]["z"] == grids[1]["data"][1]["z"]

    result.write(tmp_path / "out")
    assert _bounds(facts_near(tmp_path / "out").views["family"]) == [5.0, 20.0, None]
