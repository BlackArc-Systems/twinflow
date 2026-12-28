"""Generate or verify the contract version column in the support matrix."""

from __future__ import annotations

import argparse
import json
import tempfile
import tomllib
from contextlib import closing
from pathlib import Path

from twinflow import __version__
from twinflow.application.backup import _BACKUP_VERSION, _LEGACY_VERSION
from twinflow.application.decision_tools import DecisionTools
from twinflow.application.workspace import Workspace
from twinflow.data.calibration import CALIBRATION_REPORT_VERSION
from twinflow.data.demand_forecast import DEMAND_FORECAST_SCHEMA_VERSION
from twinflow.erp.build import BUILDER_VERSION
from twinflow.erp.schema import ERP_SCHEMA_VERSION
from twinflow.process.results import SCHEMA_VERSION as PROCESS_VERSION
from twinflow.scenario.capsule import CAPSULE_SCHEMA_VERSION
from twinflow.scheduling import SCHEMA_VERSION as SCHEDULE_VERSION

ROOT = Path(__file__).resolve().parents[1]
MATRIX = ROOT / "docs" / "enterprise" / "SUPPORT-MATRIX.md"


def versions() -> dict[str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if project["version"] != __version__:
        raise RuntimeError("Python runtime and package distribution versions must agree")
    frontend = json.loads((ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    if frontend["version"] != __version__:
        raise RuntimeError("Workspace web and Python runtime versions must agree")
    with (
        tempfile.TemporaryDirectory(prefix="twinflow-support-versions-") as directory,
        closing(Workspace(directory, ROOT / "examples")) as workspace,
    ):
        capability = workspace.capabilities()["schema_version"]
        decision = DecisionTools(workspace).contracts()["schema_version"]
    portfolio_schema = ROOT / "src" / "twinflow" / "process" / "schema" / "portfolio.schema.json"
    portfolio_version = json.loads(portfolio_schema.read_text(encoding="utf-8"))["properties"][
        "schema_version"
    ]["const"]
    if portfolio_version != PROCESS_VERSION:
        raise RuntimeError("Process results and portfolio versions must be listed separately")
    python_floor = project["requires-python"]
    return {
        "Python distribution and runtime": f"`{__version__}`, Python `{python_floor}`",
        "Workspace capability document": f"`{capability}`",
        "Decision tool contract": f"`{decision}`",
        "Scenario capsule": f"`{CAPSULE_SCHEMA_VERSION}`",
        "Canonical ERP snapshot": f"`{ERP_SCHEMA_VERSION}`",
        "ERP-built scheduling problem and `SolveRequest`": (
            f"`{SCHEDULE_VERSION}`, builder `{BUILDER_VERSION}`"
        ),
        "Process results and portfolio documents": f"integer schema `{PROCESS_VERSION}`",
        "Operational events and retained snapshots": (
            f"Shared decision contract `{decision}`. Event records omit a separate "
            "`schema_version` field"
        ),
        "Daily demand forecast evidence": f"`{DEMAND_FORECAST_SCHEMA_VERSION}`",
        "Forecast calibration report": f"`{CALIBRATION_REPORT_VERSION}`",
        "Workspace backup manifest": (
            f"`{_BACKUP_VERSION}` for current backups. Version `{_LEGACY_VERSION}` is readable "
            "with omitted project/process/decision roots"
        ),
    }


def render(current: str, expected: dict[str, str]) -> str:
    rows = current.splitlines(keepends=True)
    remaining = set(expected)
    for index, row in enumerate(rows):
        columns = row.removeprefix("| ").split(" | ", 2) if row.startswith("| ") else []
        if len(columns) != 3 or columns[0] not in expected:
            continue
        name, _, reference = columns
        if name not in remaining:
            raise RuntimeError(f"Duplicate support matrix version row for {name}")
        rows[index] = f"| {name} | {expected[name]} | {reference}"
        remaining.remove(name)
    if remaining:
        raise RuntimeError(f"Missing support matrix version rows: {', '.join(sorted(remaining))}")
    return "".join(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="refresh the checked-in version column"
    )
    args = parser.parse_args()
    current = MATRIX.read_text(encoding="utf-8")
    rendered = render(current, versions())
    if current != rendered:
        if not args.write:
            raise SystemExit(
                "Support matrix is stale. Run python scripts/support_versions.py --write"
            )
        MATRIX.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
