"""The build and rush answers name every vendor swap; an answer without one has no such key.

MCP and REST both send these models as JSON, so the check is on that JSON and on the
published output schema, which must not call the key required.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from _fake_portfolio import FakePortfolioApi, tiny_profile, tiny_shop
from test_vendor_swap_records import _with_outside_step

from twinflow.application import _planning_records as records
from twinflow.application.planning import PlanningService
from twinflow.application.workspace import Workspace
from twinflow.erp.build import RushOrder
from twinflow.mcp import _handlers
from twinflow.mcp.models import BuildProblemOutput, SnapshotInput

KEYS = {"vendor_swaps", "vendor_swap_total"}


def _answers(tmp_path: Path, rule: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The JSON of the `build_problem_from_erp` tool and of a rush insert after it."""
    workspace = Workspace(tmp_path)
    service = PlanningService(workspace, portfolio=FakePortfolioApi())
    profile = tiny_profile()
    policy = profile.erp.model_copy(update={"vendor_swap": rule})
    profile = profile.model_copy(update={"erp": policy})
    artifacts = SimpleNamespace(for_build=lambda _: (profile, None))
    services = SimpleNamespace(planning=service, planning_artifacts=artifacts)
    snapshot = _with_outside_step(tiny_shop()).model_dump(mode="json", exclude={"digest"})
    built = _handlers.build_problem_from_erp(
        cast(Any, services), cast(Any, None), SnapshotInput(snapshot=snapshot)
    )
    assert built.problem_id is not None
    solved = service.solve_portfolio(built.problem_id, request_key="solve", caller_id="arc")
    order = RushOrder.model_validate(
        {"order_id": "RUSH-1", "item_id": "WIDGET", "quantity": 2.0, "due": "2026-10-30T18:00:00Z"}
    )
    rush = service.insert_rush_order(solved.plan_ids[0], order, request_key="r", caller_id="arc")
    workspace.close()
    return built.model_dump(mode="json"), rush.model_dump(mode="json")


def test_answers_without_a_swap_have_no_new_key(tmp_path: Path) -> None:
    built, rush = _answers(tmp_path, "never")
    assert not KEYS & (set(built) | set(rush))


def test_answers_name_every_swap(tmp_path: Path) -> None:
    built, rush = _answers(tmp_path, "when_faster")
    (swap,) = built["vendor_swaps"]
    assert (swap["from_vendor_id"], swap["to_vendor_id"]) == ("SLOW", "FAST")
    assert built["vendor_swap_total"] == 1
    assert [s["operation_id"] for s in rush["vendor_swaps"]] == ["RUSH-1:OUT"]


def test_a_long_swap_list_is_cut_and_the_total_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(records, "MAX_REPORTED_SWAPS", 0)
    built, _ = _answers(tmp_path, "when_faster")
    assert "vendor_swaps" not in built
    assert built["vendor_swap_total"] == 1


def test_the_published_schema_lists_the_keys_and_does_not_require_them() -> None:
    schema = BuildProblemOutput.model_json_schema(mode="serialization")
    assert KEYS <= set(schema["properties"])
    assert not KEYS & set(schema["required"])
