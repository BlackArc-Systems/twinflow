"""The forecast limits `late_chance`, `risk_chance` and `many_late` decide the late words.

The late list and the "likely late" count are two views of one rule, so both read the same
setting. The config digest of a default setup is pinned: a new setting is left out of it
while it holds its default.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from process_records_fixture import canvas, facts, overlay, run

from twinflow import process
from twinflow.alerts import ForecastLimits
from twinflow.flow import alert_records
from twinflow.process.analysis import forecast
from twinflow.process.results import build_results
from twinflow.process.run import run_project
from twinflow.process.run_metrics import forecast_metrics
from twinflow.process.settings import AnalysisSettings, config_digest, load_analysis_settings

# Open jobs with their due hours: j1 is late in 1 of 2 runs, j2 in both.
DUE = {"j1": 18.0, "j2": 60.0}
DEFAULT_DIGEST = "174cbcc823d184a2"  # recorded before `risk_chance` and `many_late` existed


def _judged(**changes: Any) -> tuple[tuple[str, ...], dict[str, Any], str]:
    """The late list, the metrics and the level of the tiny forecast under changed settings."""
    settings = replace(AnalysisSettings.default(), **changes)
    base = run("today", settings=settings)
    jobs = tuple(
        replace(j, open_at_start=True, due_h=DUE[j.job_id], priority=1) if j.job_id in DUE else j
        for j in base.jobs
    )
    opened = replace(base, jobs=jobs, facts=replace(facts(), as_of="2026-12-04"))
    found = forecast(opened)
    assert found is not None
    metrics, _, level = forecast_metrics(build_results([opened]), settings)
    return found.late, metrics, level


@pytest.mark.parametrize("chance, late", [(0.4, 2), (0.5, 2), (0.6, 1)])
def test_the_late_list_and_the_late_count_agree(chance: float, late: int) -> None:
    listed, metrics, _ = _judged(late_chance=chance)
    assert (len(listed), metrics["likely_late"]) == (late, late)


def test_risk_chance_decides_who_is_at_risk() -> None:
    assert _judged(late_chance=0.6)[1]["at_risk"] == 1
    assert _judged(late_chance=0.6, risk_chance=0.55)[1]["at_risk"] == 0


def test_many_late_decides_the_level() -> None:
    assert _judged(late_chance=0.6)[2] == "most_on_time"
    assert _judged(late_chance=0.6, many_late=0.4)[2] == "many_late"


def test_the_default_config_digest_is_unchanged_and_a_new_value_moves_it() -> None:
    c, s = canvas(), AnalysisSettings.default()
    assert config_digest(c, overlay(c), s) == DEFAULT_DIGEST
    for change in ({"risk_chance": 0.3}, {"many_late": 0.6}):
        assert config_digest(c, overlay(c), replace(s, **change)) != DEFAULT_DIGEST


# --- the project's file and the caller's limits ------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A project whose own file says likely late from 0.6 and at risk from 0.3."""
    text = "analysis:\n  forecast: {late_chance: 0.6, risk_chance: 0.3}\n"
    (tmp_path / "process-defaults.yaml").write_text(text, encoding="utf-8")
    return tmp_path


def _limits(settings: AnalysisSettings) -> tuple[float, float, float]:
    return settings.late_chance, settings.risk_chance, settings.many_late


def test_the_projects_file_applies_when_the_caller_passes_nothing(folder: Path) -> None:
    assert _limits(load_analysis_settings(folder)) == (0.6, 0.3, 0.5)
    assert process.forecast_limits(folder) == ForecastLimits(0.6, 0.3, 0.5)


def test_the_package_file_gives_the_limits_of_a_project_without_its_own(tmp_path: Path) -> None:
    assert process.forecast_limits(tmp_path) == ForecastLimits(0.5, 0.2, 0.5)


def test_the_limits_a_caller_passes_win_over_the_file(folder: Path) -> None:
    passed = ForecastLimits(late_chance=0.4, risk_chance=0.1, many_late=0.9)
    settings = load_analysis_settings(folder, passed)
    assert _limits(settings) == (0.4, 0.1, 0.9)
    assert replace(settings, late_chance=0.6, risk_chance=0.3, many_late=0.5) == (
        load_analysis_settings(folder)
    )


def test_a_file_that_sets_risk_above_late_is_refused(tmp_path: Path) -> None:
    text = "analysis:\n  forecast: {risk_chance: 0.7}\n"
    (tmp_path / "process-defaults.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="risk_chance"):
        load_analysis_settings(tmp_path)


def test_an_older_file_with_only_a_low_late_chance_still_loads(tmp_path: Path) -> None:
    """Such a file was valid before `risk_chance` existed: no job is then at risk."""
    text = "analysis:\n  forecast: {late_chance: 0.1}\n"
    (tmp_path / "process-defaults.yaml").write_text(text, encoding="utf-8")
    assert load_analysis_settings(tmp_path).late_chance == 0.1
    with pytest.raises(ValueError, match="risk_chance"):
        process.forecast_limits(tmp_path)


def test_a_project_run_counts_late_jobs_by_the_passed_limits(tmp_path: Path) -> None:
    target = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "project", target)

    def metrics(limits: ForecastLimits | None) -> dict[str, Any]:
        doc = run_project(
            target,
            request="forecast",
            state=Path("state.yaml"),
            whatifs=[],
            runs=2,
            seed=7,
            limits=limits,
        )
        return dict(doc["metrics"])

    everyone = metrics(ForecastLimits(late_chance=0.0, risk_chance=0.0, many_late=0.5))
    assert everyone["likely_late"] == everyone["on_time_of"] == 4
    assert metrics(None)["likely_late"] < 4


@pytest.mark.parametrize(
    ("limits", "figure"),
    [
        ({"late_chance": 0, "risk_chance": 0}, "likely_late"),
        ({"risk_chance": 0}, "at_risk"),
        ({"late_chance": 0, "risk_chance": 0, "many_late_share": 1}, "level"),
    ],
)
def test_a_forecast_follows_the_limits_of_a_policy(
    tmp_path: Path, limits: dict[str, float], figure: str
) -> None:
    target = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "fixtures" / "project", target)

    def forecast_under(**chosen: float) -> dict[str, Any]:
        policy = {"id": "shop", "version": 1, "alerts": {"forecast": chosen}}
        records = alert_records(policy, forecast=process.forecast_limits(target))
        state = Path("state.yaml")
        return run_project(
            target,
            request="forecast",
            state=state,
            whatifs=[],
            runs=2,
            seed=7,
            limits=records.forecast,
        )

    def shown(doc: dict[str, Any]) -> Any:
        return doc["level"] if figure == "level" else doc["metrics"][figure]

    plain = run_project(
        target, request="forecast", state=Path("state.yaml"), whatifs=[], runs=2, seed=7
    )
    assert forecast_under() == plain
    without = (
        {k: v for k, v in limits.items() if k != "many_late_share"} if (figure == "level") else {}
    )
    assert shown(forecast_under(**limits)) != shown(forecast_under(**without))
