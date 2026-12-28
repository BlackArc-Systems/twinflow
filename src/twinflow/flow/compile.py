"""Policy to engine records: copies settings, converts units and checks that limits agree."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from twinflow.alerts import (
    DEFAULT_ALERTS,
    DEFAULT_REPORT_ALERTS,
    ForecastLimits,
    RunReportSettings,
    StockAlertSettings,
)
from twinflow.erp.profile import ErpPolicy, PlanningProfile
from twinflow.flow.policy import (
    LATEST_FINISH,
    RESCHEDULE,
    Job,
    PolicyError,
    SchedulingPolicy,
    resolve,
    stages,
)
from twinflow.scheduling import (
    FrozenZone,
    SchedulingProfile,
    SolveRequest,
    solver_accepts_id_order,
    solver_accepts_tie_break,
)

SECONDS_PER_MINUTE = 60.0
SECONDS_PER_HOUR = 3600.0
FORECAST_FIELDS = {"many_late_share": "many_late"}
"""Policy name to record name, where the policy says more plainly what is measured."""


@dataclass(frozen=True)
class AlertRecords:
    """The report limits in force. `forecast` is None when the caller gave no project numbers.

    `dataclasses.asdict` gives every number; a caller stores them with the report.
    """

    stock: StockAlertSettings
    run_report: RunReportSettings
    forecast: ForecastLimits | None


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
            default_portfolio=_pipelines(policy, job),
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


def alert_records(
    policy: str | SchedulingPolicy | Mapping[str, Any],
    *,
    stock: StockAlertSettings | None = None,
    forecast: ForecastLimits | None = None,
) -> AlertRecords:
    """The policy's report limits over the project's `stock` and `forecast` numbers.

    A limit the policy leaves unset keeps the project's number, or the engine's default when
    there is none. No project file holds the run report limits. The limits are checked after
    they are put together, and a conflict names both numbers and where each came from.
    """
    alerts = resolve(policy).alerts
    stock_set = alerts.stock.model_dump(exclude_none=True)
    report_set = alerts.run_report.model_dump(exclude_none=True)
    forecast_set = {
        FORECAST_FIELDS.get(name, name): value
        for name, value in alerts.forecast.model_dump(exclude_none=True).items()
    }
    if forecast_set and forecast is None:
        raise PolicyError(
            "forecast_limits_missing",
            "alerts.forecast is set, and no project forecast limits were given to complete it",
        )
    stock_from = "project" if stock is not None else "engine default"
    stock = stock or DEFAULT_ALERTS
    _in_order("stock", ("low_cover_days", "high_cover_days"), stock, stock_set, stock_from)
    for pair in (("risk_chance", "late_chance"), ("next_busy", "choke_busy")):
        _in_order("run_report", pair, DEFAULT_REPORT_ALERTS, report_set, "engine default")
    if forecast is not None:
        _in_order("forecast", ("risk_chance", "late_chance"), forecast, forecast_set, "project")
        forecast = replace(forecast, **forecast_set)
    return AlertRecords(
        stock=replace(stock, **stock_set),
        run_report=replace(DEFAULT_REPORT_ALERTS, **report_set),
        forecast=forecast,
    )


def _in_order(
    section: str, pair: tuple[str, str], base: object, chosen: Mapping[str, float], base_from: str
) -> None:
    """Refuse a lower limit that is over its upper one; the two cover days may not be equal."""
    low, high = (chosen.get(name, getattr(base, name)) for name in pair)
    strict = section == "stock"
    if low < high or (low == high and not strict):
        return
    first, second = (
        f"alerts.{section}.{name} = {value:g} "
        f"(from the {'policy' if name in chosen else base_from})"
        for name, value in zip(pair, (low, high), strict=True)
    )
    rule = "below" if strict else "at most"
    raise PolicyError("limits_conflict", f"{first} must be {rule} {second}")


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
        id_order=policy.solvers.id_order,
        # The buffer already covers waiting between steps.
        use_queue_time=constraints.queue_time and not policy.gates_release,
        keep_past_release=horizon.keep_past_release,
        look_back_days=horizon.look_back_days,
        whole_seconds=horizon.whole_seconds,
    )


def _frozen_zone(policy: SchedulingPolicy) -> FrozenZone | None:
    settings = policy.reschedule
    if not settings.frozen_hours:
        return None
    return FrozenZone(
        until=settings.frozen_hours * SECONDS_PER_HOUR,
        tolerance=move_tolerance(policy),
    )


def _pipelines(policy: SchedulingPolicy, job: Job) -> tuple[str, ...]:
    """The solvers of the job. Replans keep their own: a released plan is not loaded again."""
    if policy.plans_backward and job != RESCHEDULE:
        return (LATEST_FINISH,)
    pipelines: tuple[str, ...] = getattr(policy.solvers, job)
    return pipelines


def _method_params(policy: SchedulingPolicy, job: Job) -> dict[str, Any]:
    """Solver params, plus the policy settings that the solvers of this job read as params."""
    params: dict[str, Any] = {name: dict(given) for name, given in policy.solvers.params.items()}
    pipelines = _pipelines(policy, job)
    if plans_drum_first(policy, job):
        pipelines = (*pipelines, *policy.solvers.drum)
    used = {stage for pipeline in pipelines for stage in stages(pipeline)}
    if policy.solvers.tie_break != "op_id":
        for name in sorted(filter(solver_accepts_tie_break, used)):
            params[name] = {**params.get(name, {}), "tie_break": policy.solvers.tie_break}
    if LATEST_FINISH in used:
        params[LATEST_FINISH] = {"rule": policy.backward_rule(job)}
    if policy.solvers.id_order != "text":
        for name in sorted(filter(solver_accepts_id_order, used)):
            params[name] = {**params.get(name, {}), "id_order": policy.solvers.id_order}
    if RESCHEDULE in used:
        settings = policy.reschedule
        params[RESCHEDULE] = {
            **params.get(RESCHEDULE, {}),
            "max_degradation": settings.max_degradation,
            "warm_rule": settings.warm_rule,
            "improver": settings.improver,
        }
    return params
