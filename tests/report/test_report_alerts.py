"""`RunReportSettings`: when the run report calls an order late or a work centre a choke point.

Each threshold is set apart from its default on one small hand-written run folder.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from twinflow.flow import alert_records
from twinflow.report import write_run_report, write_sweep_report
from twinflow.report.report_alerts import RunReportSettings
from twinflow.report.run_view import run_view_model
from twinflow.report.sweep_view import sweep_view_model


def _span(value: float) -> dict[str, float]:
    return {"mean": value, "lo": value, "hi": value, "n": 10}


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Ten test runs: order wo-1 is late in 4 of them; mills are 96% and 80% busy."""
    states = {"wo-1": ["late"] * 4 + ["on_time"] * 6, "wo-2": ["on_time"] * 10}
    files: dict[str, Any] = {
        "intervals.json": {
            "reps": 10,
            "on_time_pct": _span(80.0),
            "utilization_by_cell": {"mill": _span(0.96), "saw": _span(0.80)},
            "completion_by_order": {"wo-1": _span(3000.0), "wo-2": _span(2000.0)},
        },
        "run_meta.json": {"run_id": "r1"},
        "plan.json": {
            "orders": [
                {"id": oid, "part": "p", "qty": 1, "release": 0.0, "due": 3600.0} for oid in states
            ]
        },
        "run_detail.json": {"horizon_s": 3600.0, "per_rep": {"due_state_by_order": states}},
    }
    for name, body in files.items():
        (tmp_path / name).write_text(json.dumps(body), encoding="utf-8")
    return tmp_path


@pytest.fixture
def sweep(tmp_path: Path) -> Path:
    """A second machine gives 95% on time, a third gives 98%."""
    path = "locations[m].capacity"
    rows = [
        {"levers": {path: n}, "on_time_pct": pct, "late_orders_per_run": 1.0}
        for n, pct in ((1, 80.0), (2, 95.0), (3, 98.0))
    ]
    (tmp_path / "summary.json").write_text(json.dumps(rows), encoding="utf-8")
    meta = {"base_values": {path: 1}}
    (tmp_path / "sweep_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return tmp_path


def _order(folder: Path, **changes: float) -> str:
    model = run_view_model(folder, alerts=RunReportSettings(**changes))
    return str({o["id"]: o["status"] for o in model["orders"]}["wo-1"])


def _centres(folder: Path, **changes: float) -> dict[str, str]:
    model = run_view_model(folder, alerts=RunReportSettings(**changes))
    return {c["id"]: c["status"] for c in model["centres"]}


def test_the_defaults_are_the_numbers_the_report_always_used(folder: Path) -> None:
    assert dataclasses.asdict(RunReportSettings()) == {
        "late_chance": 0.5,
        "risk_chance": 0.2,
        "choke_busy": 0.95,
        "next_busy": 0.75,
        "many_late_on_time": 0.7,
        "small_gain": 0.02,
    }
    assert run_view_model(folder) == run_view_model(folder, alerts=RunReportSettings())


def test_late_chance_and_risk_chance_decide_the_order_status(folder: Path) -> None:
    assert _order(folder) == "risk"
    assert _order(folder, late_chance=0.4) == "late"
    assert _order(folder, risk_chance=0.45) == "ok"


def test_choke_busy_and_next_busy_decide_the_centre_status(folder: Path) -> None:
    assert _centres(folder) == {"mill": "choke", "saw": "next"}
    assert _centres(folder, choke_busy=0.97) == {"mill": "next", "saw": "next"}
    assert _centres(folder, next_busy=0.85) == {"mill": "choke", "saw": "ok"}


def test_many_late_on_time_decides_the_level(folder: Path) -> None:
    assert run_view_model(folder)["answer"]["level"] == "most_on_time"
    strict = RunReportSettings(many_late_on_time=0.9)
    assert run_view_model(folder, alerts=strict)["answer"]["level"] == "many_late"


def test_small_gain_decides_when_the_smaller_change_ranks_first(sweep: Path) -> None:
    def first(settings: RunReportSettings) -> str:
        return str(sweep_view_model(sweep, alerts=settings)["levers"][0]["label"])

    assert first(RunReportSettings()) == "Add a third m"
    assert first(RunReportSettings(small_gain=0.05)) == "Add a second m"


def test_the_written_pages_take_the_settings(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TWINFLOW_WORKSPACE_ROOT", raising=False)
    before = write_run_report(folder).read_text(encoding="utf-8")
    after = write_run_report(folder, RunReportSettings(late_chance=0.4)).read_text(encoding="utf-8")
    assert before != after


@pytest.mark.parametrize(
    "changes",
    [
        {"late_chance": 0.1},
        {"risk_chance": -0.1},
        {"late_chance": 1.1},
        {"next_busy": 0.99},
        {"many_late_on_time": 1.5},
        {"small_gain": -0.01},
    ],
)
def test_settings_that_contradict_are_refused(changes: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must"):
        RunReportSettings(**changes)


# --- from the policy to the page -----------------------------------------------------------------


def _under(**limits: float) -> RunReportSettings:
    """The run report limits of a policy that sets these."""
    return alert_records({"id": "shop", "version": 1, "alerts": {"run_report": limits}}).run_report


@pytest.mark.parametrize(
    ("limits", "words"),
    [
        ({"late_chance": 0.4}, '"status":"late"'),
        ({"risk_chance": 0.45}, "All 2 orders have room."),
        ({"choke_busy": 0.97}, "No step is a choke point."),
        ({"next_busy": 0.85}, "The mill is the choke point."),
        ({"many_late_on_time": 0.9}, "orders are likely late."),
    ],
)
def test_the_run_page_follows_the_policy(
    folder: Path, monkeypatch: pytest.MonkeyPatch, limits: dict[str, float], words: str
) -> None:
    monkeypatch.delenv("TWINFLOW_WORKSPACE_ROOT", raising=False)
    today = write_run_report(folder).read_bytes()
    assert write_run_report(folder, _under()).read_bytes() == today
    chosen = write_run_report(folder, _under(**limits)).read_bytes()
    assert chosen != today
    assert words in json.dumps(
        run_view_model(folder, alerts=_under(**limits)), separators=(",", ":")
    )


def test_the_sweep_page_follows_the_policy(sweep: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TWINFLOW_WORKSPACE_ROOT", raising=False)
    today = write_sweep_report(sweep).read_bytes()
    assert write_sweep_report(sweep, _under()).read_bytes() == today
    assert write_sweep_report(sweep, _under(small_gain=0.05)).read_bytes() != today


def _reason(folder: Path, finish: float, **limits: float) -> str:
    """What the page says of wo-1, late in 4 of 10 runs, with this mean finish (due 3600 s)."""
    intervals = json.loads((folder / "intervals.json").read_text())
    intervals["completion_by_order"]["wo-1"] = _span(finish)
    (folder / "intervals.json").write_text(json.dumps(intervals), encoding="utf-8")
    model = run_view_model(folder, alerts=_under(**limits))
    return str({o["id"]: o["reason"] for o in model["orders"]}["wo-1"])


def test_a_low_late_limit_does_not_claim_most_of_the_runs(folder: Path) -> None:
    assert _reason(folder, 3000.0, late_chance=0.4) == "Late in 40% of test runs."


def test_a_high_risk_limit_does_not_call_a_late_order_early(folder: Path) -> None:
    assert _reason(folder, 4200.0, risk_chance=0.45).startswith("Likely 10.0 min late.")


def test_a_few_very_late_runs_do_not_read_as_early(folder: Path) -> None:
    detail = json.loads((folder / "run_detail.json").read_text())
    detail["per_rep"]["due_state_by_order"]["wo-1"] = ["late"] + ["on_time"] * 9
    (folder / "run_detail.json").write_text(json.dumps(detail), encoding="utf-8")
    assert _reason(folder, 4200.0) == ("On time in 90% of test runs, but 10.0 min late on average.")
