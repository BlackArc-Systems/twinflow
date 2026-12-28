"""The policy: defaults, presets, reference digest and the settings it refuses."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from twinflow.flow.policy import PRESETS, PolicyError, SchedulingPolicy, policy_ref, resolve
from twinflow.scheduling import ObjectiveKind, primary_kind


def _policy(**sections: Any) -> SchedulingPolicy:
    return SchedulingPolicy.model_validate({"id": "shop", "version": 1, **sections})


def _refusal(**sections: Any) -> str:
    with pytest.raises(ValidationError) as caught:
        _policy(**sections)
    return caught.value.errors()[0]["type"]


def test_each_preset_is_named_by_its_policy_id() -> None:
    assert set(PRESETS) == {"default", "due_date_basic", "optimized_drum", "protected_flow"}
    assert all(name == policy.id for name, policy in PRESETS.items())


def test_due_date_basic_changes_only_the_daily_solver() -> None:
    changed, base = PRESETS["due_date_basic"], PRESETS["default"]
    assert changed.solvers.daily == ("edd",)
    solvers = changed.solvers.model_copy(update={"daily": base.solvers.daily})
    assert changed.model_copy(update={"id": base.id, "solvers": solvers}) == base


def test_optimized_drum_is_about_on_time_delivery() -> None:
    policy = PRESETS["optimized_drum"]
    assert policy.solvers.drum == ("ortools", "atcs->beam")
    assert (policy.solvers.daily, policy.solvers.what_if) == (("edd",), ("atcs->tabu",))
    assert primary_kind(policy.objective.goal) is ObjectiveKind.WEIGHTED_TARDINESS
    assert primary_kind(PRESETS["default"].objective.goal) is ObjectiveKind.MAKESPAN


def test_resolve_takes_a_name_a_policy_or_its_json() -> None:
    policy = _policy()
    assert resolve("default") is PRESETS["default"]
    assert resolve(policy) is policy
    assert resolve(policy.model_dump(mode="json")) == policy


def test_resolve_names_an_unknown_preset() -> None:
    with pytest.raises(PolicyError, match="nightly") as caught:
        resolve("nightly")
    assert caught.value.code == "unknown_policy"


def test_resolve_names_the_bad_setting_without_its_value() -> None:
    with pytest.raises(PolicyError, match=r"horizon\.days") as caught:
        resolve({"id": "shop", "version": 1, "horizon": {"days": 98765}})
    assert caught.value.code == "invalid_policy"
    assert "98765" not in str(caught.value)


def test_policy_ref_digest_follows_the_content() -> None:
    policy = _policy()
    ref = policy_ref(policy)
    assert (ref.id, ref.version, len(ref.digest)) == ("shop", 1, 64)
    assert policy_ref(_policy()) == ref
    assert policy_ref(_policy(horizon={"days": 30})).digest != ref.digest


def test_digest_ignores_key_order_and_int_or_float_spelling() -> None:
    one = _policy(objective={"tier_weights": {1: 1, 2: 2, 4: 8}})
    two = _policy(objective={"tier_weights": {4: 8.0, 2: 2.0, 1: 1.0}})
    assert policy_ref(one).digest == policy_ref(two).digest


def test_policy_is_frozen_and_closed() -> None:
    with pytest.raises(ValidationError):
        _policy().version = 2  # type: ignore[misc]
    assert _refusal(solvers={"nightly": ["edd"]}) == "extra_forbidden"


def test_version_starts_at_one() -> None:
    assert _refusal(version=0) == "greater_than_equal"


def test_insert_is_a_choice_for_a_rush_only() -> None:
    assert _policy(reschedule={"on_rush": "insert"}).reschedule.on_rush == "insert"
    assert _refusal(reschedule={"on_scrap": "insert"}) == "literal_error"


@pytest.mark.parametrize("job", ["daily", "drum", "what_if", "reschedule"])
def test_an_unregistered_solver_is_refused(job: str) -> None:
    assert _refusal(solvers={job: ["edd->no_such_solver"]}) == "unknown_solver"


def test_an_unregistered_improver_is_refused() -> None:
    assert _refusal(reschedule={"improver": "no_such_solver"}) == "unknown_solver"


def test_params_for_an_unregistered_solver_are_refused() -> None:
    assert _refusal(solvers={"params": {"no_such_solver": {"a": 1}}}) == "unknown_solver"


def test_a_reschedule_setting_is_refused_as_a_solver_param() -> None:
    params = {"reschedule": {"max_degradation": 0.2}}
    assert _refusal(solvers={"params": params}) == "setting_given_twice"


def test_the_material_order_is_one_of_two_words() -> None:
    assert _refusal(objective={"material_order": "luck"}) == "literal_error"


def test_a_drum_center_needs_drum_solvers() -> None:
    assert _refusal(constraints={"drum_center": "OVEN"}) == "drum_solvers_missing"


def test_learning_needs_a_solver_that_reads_the_table() -> None:
    assert _refusal(solvers={"learning": "table"}) == "learning_unsupported"
    assert _policy(solvers={"daily": ["atcs"], "learning": "table"}).solvers.learning == "table"


def test_engine_rules_on_weights_and_load_targets_hold_at_the_policy() -> None:
    assert _refusal(objective={"tier_weights": {1: 1.0}}) == "value_error"
    assert _refusal(objective={"robustness_load_targets": [0.7, 0.9]}) == "value_error"


def test_a_tie_break_needs_a_dispatch_solver() -> None:
    assert _refusal(solvers={"tie_break": "due"}) == "tie_break_unsupported"
    assert _policy(solvers={"daily": ["edd"], "tie_break": "due"}).solvers.tie_break == "due"


def test_tie_break_is_refused_as_a_solver_param() -> None:
    params = {"edd": {"tie_break": "due"}}
    assert _refusal(solvers={"params": params}) == "setting_given_twice"


def test_a_campaign_limit_needs_a_setup_family() -> None:
    assert _refusal(constraints={"max_family_campaign": 3}) == "setup_family_missing"


def test_a_campaign_limit_is_refused_with_a_solver_that_cannot_keep_it() -> None:
    limit = {"max_family_campaign": 3}
    names = "cannot be kept by: baseline, reschedule, rush_insert"
    with pytest.raises(ValidationError, match=names) as caught:
        _policy(constraints=limit, setups={"family_param": "color"})
    assert caught.value.errors()[0]["type"] == "campaign_limit_unsupported"
    able = {"daily": ["edd"], "what_if": ["atcs"], "reschedule": ["edd"]}
    replan = {"on_rush": "replan"}
    policy = _policy(
        constraints=limit, setups={"family_param": "color"}, solvers=able, reschedule=replan
    )
    assert policy.constraints.max_family_campaign == 3


@pytest.mark.parametrize("share", [0, 1])
def test_the_drum_share_is_strictly_between_nothing_and_everything(share: float) -> None:
    assert _refusal(solvers={"drum_share": share}) in ("greater_than", "less_than")
