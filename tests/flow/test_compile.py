"""Policy to engine profile: defaults keep today's behavior, and each setting lands in one place."""

from __future__ import annotations

from typing import Any

import pytest

from twinflow.erp.profile import ErpPolicy, PlanningProfile
from twinflow.flow.compile import to_profile
from twinflow.flow.policy import Job, SchedulingPolicy, resolve
from twinflow.scheduling import SchedulingProfile

TODAY = PlanningProfile(scheduling=SchedulingProfile(), erp=ErpPolicy())
WEIGHTS = {
    "light": [{"kind": "makespan", "weight": 1.0}],
    "heavy": [{"kind": "makespan", "weight": 2.0}],
}
SETUPS = {"PRESS": {"id": "colors", "terms": [], "default_seconds": 60.0}}


def _policy(section: str, **settings: Any) -> SchedulingPolicy:
    return resolve({"id": "default", "version": 1, section: settings})


def _changes(profile: PlanningProfile, base: PlanningProfile) -> dict[str, Any]:
    """`part.field -> new value` for every field that differs from `base`."""
    found = {}
    for part in ("scheduling", "erp", "simulation"):
        new, old = getattr(profile, part), getattr(base, part)
        for field in type(new).model_fields:
            if getattr(new, field) != getattr(old, field):
                value = getattr(new, field)
                found[f"{part}.{field}"] = (
                    value.model_dump(mode="json") if hasattr(value, "model_dump") else value
                )
    return found


def test_the_default_policy_is_todays_profile() -> None:
    assert to_profile(resolve("default")) == TODAY


@pytest.mark.parametrize(
    ("section", "settings", "expected"),
    [
        (
            "objective",
            {"goal": {"mode": "lexicographic", "levels": [{"kind": "tardy_count"}]}},
            {
                "scheduling.objective": {
                    "mode": "lexicographic",
                    "levels": [
                        {"kind": "tardy_count", "tolerance": 0.0, "tolerance_kind": "absolute"}
                    ],
                }
            },
        ),
        (
            "objective",
            {"menu_axes": ["cost", "makespan"]},
            {"scheduling.menu_axes": ("cost", "makespan")},
        ),
        (
            "objective",
            {"tier_weights": {1: 1, 2: 3, 4: 9}},
            {"scheduling.class_weights": {1: 1.0, 2: 3.0, 4: 9.0}},
        ),
        ("objective", {"customer_tiers": {"A": 4}}, {"erp.class_weights": {"A": 4}}),
        ("objective", {"default_tier": 2}, {"erp.default_class": 2}),
        ("objective", {"stock_tier": 2}, {"erp.stock_class": 2}),
        ("objective", {"rush_tier": 2}, {"erp.rush_class": 2}),
        ("objective", {"material_order": "class"}, {"erp.material_order": "class"}),
        ("objective", {"expedite_tier": 2}, {"scheduling.expedite_class": 2}),
        (
            "objective",
            {"robustness_load_targets": [0.8, 0.5]},
            {"scheduling.robustness_load_targets": (0.8, 0.5)},
        ),
        ("reschedule", {"churn_weight": 2.5}, {"scheduling.churn_weight": 2.5}),
        ("solvers", {"daily": ["edd", "atcs"]}, {"scheduling.default_portfolio": ("edd", "atcs")}),
        ("solvers", {"workers": 3}, {"scheduling.workers": 3}),
        (
            "solvers",
            {"budget_seconds": {"daily": 4}},
            {"scheduling.time_budget_seconds": 4.0},
        ),
        (
            "solvers",
            {"params": {"tabu": {"tenure": 5}}},
            {"scheduling.method_params": {"tabu": {"tenure": 5}}},
        ),
        ("constraints", {"overtime": False}, {"erp.use_overtime": False}),
        ("constraints", {"alternate_penalty_minutes": 2}, {"erp.alternate_penalty_seconds": 120.0}),
        ("constraints", {"alternate_machines": False}, {"erp.use_alternates": False}),
        ("constraints", {"outside_vendor_swap": "when_faster"}, {"erp.vendor_swap": "when_faster"}),
        (
            "setups",
            {"family_param": "color"},
            {"erp.setup_family_param": "color"},
        ),
        ("horizon", {"days": 14}, {"erp.horizon_days": 14}),
        ("horizon", {"hard": True}, {"erp.hard_horizon": True}),
        ("horizon", {"due_at": "start_of_day"}, {"erp.due_at": "start_of_day"}),
        ("horizon", {"shortage": "hold"}, {"erp.shortage_policy": "hold"}),
        ("horizon", {"po_grace_hours": 2}, {"erp.po_past_due_grace_seconds": 7200.0}),
        ("horizon", {"shift_crossing": "forbid"}, {"erp.shift_crossing_default": "forbid"}),
        ("horizon", {"batch_shift_crossing": "pause"}, {"erp.batch_shift_crossing": "pause"}),
    ],
)
def test_one_setting_changes_one_engine_field(
    section: str, settings: dict[str, Any], expected: dict[str, Any]
) -> None:
    assert _changes(to_profile(_policy(section, **settings)), TODAY) == expected


def test_load_weights_and_setup_functions_reach_the_engine_whole() -> None:
    weights = to_profile(_policy("objective", load_weights=WEIGHTS)).scheduling.load_weights
    assert weights is not None and weights.heavy[0].weight == 2.0
    functions = to_profile(_policy("setups", functions=SETUPS)).erp.setup_functions
    assert functions["PRESS"].default_seconds == 60.0


def test_the_tie_break_goes_to_each_dispatch_solver_of_the_job() -> None:
    policy = _policy("solvers", daily=["edd", "atcs->tabu"], tie_break="weight")
    params = to_profile(policy).scheduling.method_params
    assert params == {"edd": {"tie_break": "weight"}, "atcs": {"tie_break": "weight"}}


@pytest.mark.parametrize(
    ("job", "center", "reached"),
    [("daily", "OVEN", True), ("what_if", "OVEN", True), ("daily", None, False)],
)
def test_the_tie_break_reaches_the_drum_solvers_when_the_drum_is_planned(
    job: Job, center: str | None, reached: bool
) -> None:
    policy = resolve(
        {
            "id": "shop",
            "version": 1,
            "solvers": {"drum": ["atcs->beam"], "tie_break": "weight"},
            "constraints": {"drum_center": center},
        }
    )
    assert ("atcs" in to_profile(policy, job).scheduling.method_params) == reached


def test_a_replan_skips_the_drum_and_its_tie_break() -> None:
    policy = _policy("solvers", drum=["edd"], tie_break="weight", reschedule=["atcs"])
    policy = policy.model_copy(
        update={"constraints": policy.constraints.model_copy(update={"drum_center": "OVEN"})}
    )
    assert to_profile(policy, "reschedule").scheduling.method_params == {
        "atcs": {"tie_break": "weight"}
    }


@pytest.mark.parametrize("job", ["what_if", "reschedule"])
def test_each_job_has_its_own_solvers_and_budget(job: Job) -> None:
    policy = _policy("solvers", **{job: ["edd"]}, budget_seconds={job: 3})
    scheduling = to_profile(policy, job).scheduling
    assert (scheduling.default_portfolio, scheduling.time_budget_seconds) == (("edd",), 3.0)
    assert to_profile(policy) == TODAY


def test_the_frozen_window_applies_only_when_a_plan_is_revised() -> None:
    policy = _policy("reschedule", frozen_hours=8, frozen_tolerance_minutes=5)
    assert to_profile(policy) == TODAY
    zone = to_profile(policy, "reschedule", revising=True).scheduling.frozen_zone
    assert zone is not None and (zone.until, zone.tolerance) == (28_800.0, 300.0)
    assert to_profile(resolve("default"), revising=True) == TODAY


@pytest.mark.parametrize(
    ("setting", "value"), [("max_degradation", 0.2), ("warm_rule", "edd"), ("improver", "sa")]
)
def test_reschedule_settings_become_params_of_the_reschedule_solver(
    setting: str, value: object
) -> None:
    def params(policy: SchedulingPolicy) -> dict[str, Any]:
        return dict(to_profile(policy, "reschedule").scheduling.method_params["reschedule"])

    base = params(resolve("default"))
    assert base == {"max_degradation": 0.05, "warm_rule": "atcs", "improver": "tabu"}
    assert params(_policy("reschedule", **{setting: value})) == {**base, setting: value}
