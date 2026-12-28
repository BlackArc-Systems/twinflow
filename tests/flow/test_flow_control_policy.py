"""The flow control settings: names, options, defaults, and what is refused by name."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from twinflow.flow import policy as policy_module
from twinflow.flow.policy import PRESETS, PolicyError, SchedulingPolicy, policy_ref, resolve

DEFAULT_DIGEST = "80e71ca7e3437e34dc43ca5069285792937816e11d56e86dc511e9264953b618"


def _policy(**flow_control: Any) -> SchedulingPolicy:
    data = {"id": "shop", "version": 1, "flow_control": flow_control}
    return SchedulingPolicy.model_validate(data)


def _refusal(**flow_control: Any) -> tuple[str, str]:
    """The setting at fault and the kind of error."""
    with pytest.raises(ValidationError) as caught:
        _policy(**flow_control)
    (error,) = caught.value.errors()
    return ".".join(map(str, error["loc"])), error["type"]


def test_the_defaults_are_the_behavior_of_today() -> None:
    settings = PRESETS["default"].flow_control
    assert (settings.release_rule, settings.loading) == ("at_order", "forward")
    assert (settings.buffer_ratio, settings.shipping_buffer_hours) == (None, None)


def test_no_preset_has_a_built_in_buffer() -> None:
    for policy in PRESETS.values():
        settings = policy.flow_control
        assert (settings.buffer_ratio, settings.shipping_buffer_hours) == (None, None), policy.id


def test_the_option_lists_hold_only_what_is_built() -> None:
    assert get_args(policy_module.ReleaseRule) == ("at_order", "buffer_gate", "rope")
    assert get_args(policy_module.Loading) == ("forward", "backward_then_forward")


@pytest.mark.parametrize("rule", ["at_order", "buffer_gate"])
def test_each_built_release_rule_is_accepted(rule: str) -> None:
    assert _policy(release_rule=rule).flow_control.release_rule == rule


@pytest.mark.parametrize("loading", ["forward", "backward_then_forward"])
def test_each_built_loading_is_accepted(loading: str) -> None:
    assert _policy(loading=loading).flow_control.loading == loading


@pytest.mark.parametrize("rule", ["backward_date", "load_norm", "luck", ""])
def test_a_release_rule_that_is_not_built_is_refused_by_name(rule: str) -> None:
    assert _refusal(release_rule=rule) == ("flow_control.release_rule", "literal_error")


@pytest.mark.parametrize("loading", ["backward", "sideways", ""])
def test_a_loading_that_is_not_built_is_refused_by_name(loading: str) -> None:
    assert _refusal(loading=loading) == ("flow_control.loading", "literal_error")


def test_the_constraint_buffer_stays_out_of_the_document_at_its_default() -> None:
    unset = _policy(release_rule="buffer_gate", constraint_buffer_hours=None)
    assert "constraint_buffer_hours" not in unset.model_dump(mode="json")["flow_control"]
    assert policy_ref(unset) == policy_ref(_policy(release_rule="buffer_gate"))


@pytest.mark.parametrize("hours", [0, -1])
def test_a_constraint_buffer_that_is_not_above_zero_is_refused(hours: float) -> None:
    refused = _refusal(constraint_buffer_hours=hours)
    assert refused == ("flow_control.constraint_buffer_hours", "greater_than")


def test_resolve_names_the_refused_setting() -> None:
    with pytest.raises(PolicyError, match=r"flow_control\.release_rule") as caught:
        resolve({"id": "shop", "version": 1, "flow_control": {"release_rule": "luck"}})
    assert caught.value.code == "invalid_policy"


@pytest.mark.parametrize(
    ("setting", "value", "kind"),
    [
        ("buffer_ratio", 0, "greater_than"),
        ("buffer_ratio", -0.5, "greater_than"),
        ("buffer_ratio", 100.1, "less_than_equal"),
        ("buffer_ratio", float("nan"), "finite_number"),
        ("buffer_ratio", float("inf"), "finite_number"),
        ("shipping_buffer_hours", 0, "greater_than"),
        ("shipping_buffer_hours", 8784.1, "less_than_equal"),
        ("shipping_buffer_hours", float("inf"), "finite_number"),
    ],
)
def test_a_buffer_outside_its_range_is_refused(setting: str, value: float, kind: str) -> None:
    assert _refusal(**{setting: value}) == (f"flow_control.{setting}", kind)


def test_a_buffer_at_its_upper_limit_is_accepted() -> None:
    assert _policy(buffer_ratio=100).flow_control.buffer_ratio == 100
    assert _policy(shipping_buffer_hours=8784).flow_control.shipping_buffer_hours == 8784


def test_two_ways_to_size_one_buffer_are_refused() -> None:
    _, kind = _refusal(buffer_ratio=1, shipping_buffer_hours=8)
    assert kind == "setting_given_twice"


def test_the_section_stays_out_of_the_document_at_its_default() -> None:
    assert PRESETS["default"].flow_control.release_rule == "at_order"
    assert "flow_control" not in PRESETS["default"].model_dump(mode="json")
    assert policy_ref(PRESETS["default"]).digest == DEFAULT_DIGEST
    spelled_out = _policy(release_rule="at_order", loading="forward", buffer_ratio=None)
    bare = SchedulingPolicy(id="shop", version=1)
    assert policy_ref(spelled_out) == policy_ref(bare)


@pytest.mark.parametrize(
    "changed",
    [
        {"release_rule": "buffer_gate"},
        {"loading": "backward_then_forward"},
        {"buffer_ratio": 2.0},
        {"shipping_buffer_hours": 16.0},
    ],
)
def test_each_setting_reads_back_and_changes_the_digest(changed: dict[str, Any]) -> None:
    chosen = _policy(**changed)
    assert resolve(chosen.model_dump(mode="json")) == chosen
    assert policy_ref(chosen).digest != policy_ref(_policy()).digest
