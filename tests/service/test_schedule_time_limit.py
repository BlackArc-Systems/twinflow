"""The longest schedule solve is one constant that REST, MCP, the CLI and the workspace share."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from twinflow.application.decision_tools import DecisionTools
from twinflow.application.solver_port import MAX_SCHEDULE_SECONDS
from twinflow.application.workspace import Workspace
from twinflow.cli import schedule as cli_schedule
from twinflow.mcp import catalogue
from twinflow.mcp.models import ScheduleOperationsInput, SolveScheduleSnapshotInput
from twinflow.service.decisions import ScheduleRequest, ScheduleSolveRequest

SRC = Path(__file__).resolve().parents[2] / "src" / "twinflow"
SURFACES = ("service/decisions.py", "mcp/models.py", "application/workspace.py")
SURFACES += ("application/decision_tools.py", "cli/schedule.py")


@pytest.mark.parametrize(
    "model",
    [ScheduleOperationsInput, SolveScheduleSnapshotInput, ScheduleRequest, ScheduleSolveRequest],
)
def test_every_request_model_caps_the_time_limit_at_the_constant(model: type) -> None:
    schema = model.model_json_schema()["properties"]["time_limit"]  # type: ignore[attr-defined]
    assert schema["maximum"] == MAX_SCHEDULE_SECONDS == 30


def test_the_workspace_says_the_constant_when_it_refuses(tmp_path: Path) -> None:
    words = f"from 0 to {MAX_SCHEDULE_SECONDS} seconds"
    workspace = Workspace(tmp_path)
    with pytest.raises(ValueError, match=words):
        DecisionTools(workspace).schedule({}, "baseline", MAX_SCHEDULE_SECONDS + 1)
    workspace.close()


def test_the_tool_timeout_allows_the_longest_solve() -> None:
    assert catalogue.SCHEDULE_TIMEOUT_SECONDS == MAX_SCHEDULE_SECONDS + catalogue.GRACE_SECONDS
    assert not hasattr(cli_schedule, "MAX_TIME_LIMIT_SECONDS")


@pytest.mark.parametrize("name", SURFACES)
def test_no_surface_writes_the_number_again(name: str) -> None:
    text = (SRC / name).read_text(encoding="utf-8")
    assert not re.search(r"le=30\b|<= 30\b|= 30\.0|schedule_seconds\": 30|to 30 seconds", text)
