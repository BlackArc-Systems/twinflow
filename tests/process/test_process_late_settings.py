"""`forecast.late_chance`, `forecast.risk_chance` and `forecast.many_late` decide every late word.

The late list and the "likely late" count are two views of one rule, so both read the same
setting. The config digest of a default setup is pinned: a new setting is left out of it
while it holds its default.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from process_records_fixture import canvas, facts, overlay, run

from twinflow.process.analysis import forecast
from twinflow.process.results import build_results
from twinflow.process.run import _forecast_metrics
from twinflow.process.settings import AnalysisSettings, config_digest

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
    metrics, _, level = _forecast_metrics(build_results([opened]), settings)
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
