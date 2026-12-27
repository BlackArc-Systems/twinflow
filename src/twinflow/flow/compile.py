"""Policy to engine profile: copies settings and converts units. It computes nothing else."""

from __future__ import annotations

from typing import Any

from twinflow.erp.profile import ErpPolicy, PlanningProfile
from twinflow.flow.policy import (
    RESCHEDULE,
    Job,
    SchedulingPolicy,
    stages,
)
from twinflow.scheduling import (
    FrozenZone,
    SchedulingProfile,
    SolveRequest,
    solver_accepts_tie_break,
)

SECONDS_PER_MINUTE = 60.0
SECONDS_PER_HOUR = 3600.0


def to_profile(
    policy: SchedulingPolicy, job: Job = "daily", *, revising: bool = False
) -> PlanningProfile:
    """The engine profile for one job. `revising` adds the frozen window of a released plan."""
    objective, solvers = policy.objective, policy.solvers
    return PlanningProfile(
        scheduling=SchedulingProfile(
            class_weights=dict(objective.tier_weights),
            objective=objective.goal,
            frozen_zone=_frozen_zone(policy) if revising else None,
            time_budget_seconds=getattr(solvers.budget_seconds, job),
            robustness_load_targets=objective.robustness_load_targets,
            default_portfolio=getattr(solvers, job),
            method_params=_method_params(policy, job),
            menu_axes=objective.menu_axes,
            load_weights=objective.load_weights,
            churn_weight=policy.reschedule.churn_weight,
            workers=solvers.workers,
            expedite_class=objective.expedite_tier,
        ),
        erp=_erp(policy),
    )


def with_campaign_limit(request: SolveRequest, policy: SchedulingPolicy) -> SolveRequest:
    """The request with the limit on work of one setup family in a row; unchanged without one."""
    limit = policy.constraints.max_family_campaign
    if limit is None:
        return request
    problem = request.problem.model_copy(update={"max_family_campaign": limit})
    return request.model_copy(update={"problem": problem})


def plans_drum_first(policy: SchedulingPolicy, job: Job) -> bool:
    """Daily and what-if plans do, when the policy names a drum. Replans never do."""
    return job != "reschedule" and policy.constraints.drum_center is not None


def move_tolerance(policy: SchedulingPolicy) -> float:
    """Seconds a step may shift before it counts as moved."""
    return policy.reschedule.frozen_tolerance_minutes * SECONDS_PER_MINUTE


def _erp(policy: SchedulingPolicy) -> ErpPolicy:
    objective, constraints, horizon = policy.objective, policy.constraints, policy.horizon
    return ErpPolicy(
        class_weights=dict(objective.customer_tiers),
        default_class=objective.default_tier,
        stock_class=objective.stock_tier,
        rush_class=objective.rush_tier,
        material_order=objective.material_order,
        alternate_penalty_seconds=constraints.alternate_penalty_minutes * SECONDS_PER_MINUTE,
        shortage_policy=horizon.shortage,
        due_at=horizon.due_at,
        horizon_days=horizon.days,
        hard_horizon=horizon.hard,
        po_past_due_grace_seconds=horizon.po_grace_hours * SECONDS_PER_HOUR,
        setup_family_param=policy.setups.family_param,
        setup_functions=dict(policy.setups.functions),
        use_overtime=constraints.overtime,
        shift_crossing_default=horizon.shift_crossing,
        batch_shift_crossing=horizon.batch_shift_crossing,
        use_alternates=constraints.alternate_machines,
        vendor_swap=constraints.outside_vendor_swap,
    )


def _frozen_zone(policy: SchedulingPolicy) -> FrozenZone | None:
    settings = policy.reschedule
    if not settings.frozen_hours:
        return None
    return FrozenZone(
        until=settings.frozen_hours * SECONDS_PER_HOUR,
        tolerance=move_tolerance(policy),
    )


def _method_params(policy: SchedulingPolicy, job: Job) -> dict[str, Any]:
    """Solver params, plus the policy settings that the solvers of this job read as params."""
    params: dict[str, Any] = {name: dict(given) for name, given in policy.solvers.params.items()}
    pipelines: tuple[str, ...] = getattr(policy.solvers, job)
    if plans_drum_first(policy, job):
        pipelines = (*pipelines, *policy.solvers.drum)
    used = {stage for pipeline in pipelines for stage in stages(pipeline)}
    if policy.solvers.tie_break != "op_id":
        for name in sorted(filter(solver_accepts_tie_break, used)):
            params[name] = {**params.get(name, {}), "tie_break": policy.solvers.tie_break}
    if RESCHEDULE in used:
        settings = policy.reschedule
        params[RESCHEDULE] = {
            **params.get(RESCHEDULE, {}),
            "max_degradation": settings.max_degradation,
            "warm_rule": settings.warm_rule,
            "improver": settings.improver,
        }
    return params
