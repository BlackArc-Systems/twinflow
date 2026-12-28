"""Fields added after `twinflow.erp/1` shipped do not change a stored digest at their default.

A stored profile, snapshot or problem is addressed and signed by the SHA-256 of its JSON. A
new field is left out of that JSON while it holds its default (`exclude_if` on the field), so
every digest recorded before the field existed still matches. The pins below were recorded on
commit c32c75d, before `use_alternates`, `vendor_swap`, `outside_alternates`,
`SchedulingProfile.expedite_class` and `Problem.max_family_campaign` existed.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from _factories import full_snapshot
from fixtures.generate import small_shop

from twinflow.application.artifacts import SignedArtifactStore
from twinflow.application.planning_artifacts import PlanningArtifacts
from twinflow.application.repository import WorkspaceRepository
from twinflow.erp.build import build_problem_from_erp
from twinflow.erp.digest import parse_snapshot, snapshot_digest
from twinflow.erp.profile import PlanningProfile, load_planning_profile, profile_digest
from twinflow.erp.schema import ErpSnapshot

DEFAULT_PROFILE = "3c911f32677337b7160255a70f60313522bf9710b91e6b13c5a7b5d6d5ab04d6"
FULL_SNAPSHOT = "5f727956f040942f7d05aede36c0cdf1491e2f5582c5fc480241092edea071e2"
SMALL_SHOP = "41c668833b183267129fd23a8841d850ced3558cd4d8869aa341a8e5a4dada73"
SMALL_SHOP_PROBLEM = "d693823b62f1b3dbc2fbc19bb3c9f870a62dac8d58c534497419cb3e16b7ec52"


class _Signer:
    """A stand-in key: the store only needs sign, verify and a key id."""

    key_id = "test-key"
    public_key_raw = b"public"

    def sign(self, data: bytes) -> bytes:
        return b"signed:" + data

    def verify(self, data: bytes, signature: bytes) -> bool:
        return signature == self.sign(data)


def _with_alternates(alternates: list[dict[str, Any]]) -> dict[str, Any]:
    data = full_snapshot()
    data["production_orders"][0]["operations"][2]["outside_alternates"] = alternates
    return data


def test_default_profile_digest_is_unchanged() -> None:
    assert profile_digest(load_planning_profile("")) == DEFAULT_PROFILE


def test_writing_a_default_out_loud_gives_the_same_digest() -> None:
    erp = 'use_alternates = true\nvendor_swap = "never"\nmaterial_order = "due"\n'
    text = f"expedite_class = 4\n[erp]\n{erp}"
    assert profile_digest(load_planning_profile(text)) == DEFAULT_PROFILE


@pytest.mark.parametrize(
    "text",
    [
        "[erp]\nuse_alternates = false\n",
        '[erp]\nvendor_swap = "when_faster"\n',
        '[erp]\nmaterial_order = "class"\n',
        "expedite_class = 2\n",
    ],
)
def test_a_changed_setting_changes_the_profile_digest(text: str) -> None:
    assert profile_digest(load_planning_profile(text)) != DEFAULT_PROFILE


def test_snapshot_digests_are_unchanged() -> None:
    assert snapshot_digest(ErpSnapshot.model_validate(full_snapshot())) == FULL_SNAPSHOT
    assert snapshot_digest(ErpSnapshot.model_validate(small_shop())) == SMALL_SHOP


def test_empty_vendor_alternates_keep_the_snapshot_digest_and_named_ones_change_it() -> None:
    empty = ErpSnapshot.model_validate(_with_alternates([]))
    named = ErpSnapshot.model_validate(_with_alternates([{"vendor_id": "v2", "lead_seconds": 1}]))
    assert snapshot_digest(empty) == FULL_SNAPSHOT
    assert snapshot_digest(named) != FULL_SNAPSHOT


def test_a_snapshot_stored_with_its_old_digest_still_parses() -> None:
    parsed = parse_snapshot({**full_snapshot(), "digest": FULL_SNAPSHOT})
    assert isinstance(parsed, ErpSnapshot), parsed


def test_default_problem_digest_is_unchanged() -> None:
    result = build_problem_from_erp(
        ErpSnapshot.model_validate(small_shop()), load_planning_profile("")
    )
    assert result.problem_digest == SMALL_SHOP_PROBLEM


def test_a_family_campaign_limit_is_dumped_only_when_set() -> None:
    result = build_problem_from_erp(
        ErpSnapshot.model_validate(small_shop()), load_planning_profile("")
    )
    assert result.request is not None
    problem = result.request.problem
    assert "max_family_campaign" not in problem.model_dump(mode="json")
    limited = problem.model_copy(update={"max_family_campaign": 3})
    assert limited.model_dump(mode="json")["max_family_campaign"] == 3


@pytest.mark.parametrize("text", ["", '[erp]\nuse_alternates = false\nvendor_swap = "when_faster"'])
def test_a_signed_profile_re_digests_to_its_signed_digest(tmp_path: Any, text: str) -> None:
    """The store hashes the plain dump and the loader re-digests: both must agree."""
    store = SignedArtifactStore(
        WorkspaceRepository(tmp_path / "workspace"),
        _Signer(),
        clock=lambda: dt.datetime(2026, 10, 5, tzinfo=dt.UTC),
    )
    profile = load_planning_profile(text)
    ref = store.put("planning_profiles", profile, caller_id="planner")
    loaded, provenance = PlanningArtifacts(store, local_mode=False).profile(None)
    assert isinstance(loaded, PlanningProfile)
    assert loaded == profile
    assert provenance.profile_digest == ref.digest == profile_digest(profile)
