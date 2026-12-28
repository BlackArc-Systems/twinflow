"""The scheduling policy: every setting a planner may choose, with today's behavior as default.

A policy is data. It is frozen, closed to unknown fields and bounded. Settings that cannot
work together are refused here, with a named error, when the policy alone shows it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from twinflow.erp.profile import (
    MAX_CALENDAR_DAYS,
    MAX_HORIZON_DAYS,
    ErpPolicy,
    MaterialOrder,
    ShiftCrossing,
)
from twinflow.scheduling import (
    DRUM_SHARE,
    Id,
    IdOrder,
    Lexicographic,
    LexicographicLevel,
    LoadWeights,
    MenuAxes,
    MethodParams,
    ObjectiveKind,
    ObjectiveSpec,
    Pipeline,
    SchedulingProfile,
    SetupFunction,
    WeightClass,
    available_solvers,
    is_registered_solver,
    solver_accepts_id_order,
    solver_accepts_tie_break,
    solver_honors_family_campaign,
)

SCHEMA_VERSION = "twinflow.policy/1"
MAX_ENTRIES = 10_000
MAX_SOLVERS = 64
MAX_HOURS = 8_784
MAX_BUFFER_RATIO = 100
RESCHEDULE = "reschedule"
RUSH_INSERT = "rush_insert"
LATEST_FINISH = "latest_finish"
"""The solver of a backward plan. Only `flow_control.loading` may ask for it."""
BASELINE = "baseline"
ATCS = "atcs"
RESCHEDULE_SETTINGS = ("churn_weight", "improver", "max_degradation", "warm_rule")

_ENGINE = SchedulingProfile()
_ERP = ErpPolicy()

Job = Literal["daily", "what_if", "reschedule"]
ReleaseRule = Literal["at_order", "buffer_gate", "rope"]
Loading = Literal["forward", "backward_then_forward"]
Reaction = Literal["replan", "ignore"]
RushReaction = Literal["replan", "insert", "ignore"]
Budget = Annotated[float, Field(gt=0, le=300)]
Hours = Annotated[float, Field(ge=0, le=MAX_HOURS)]
Minutes = Annotated[float, Field(ge=0, le=MAX_HOURS * 60)]
Percent = Annotated[float, Field(ge=0, le=100)]
Ratio = Annotated[float, Field(ge=0)]
Share = Annotated[float, Field(ge=0, le=1)]
Days = Annotated[float, Field(gt=0)]
Pipelines = Annotated[tuple[Pipeline, ...], Field(min_length=1, max_length=MAX_SOLVERS)]


class PolicyError(ValueError):
    """A policy that cannot be used. `code` names the reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def stages(pipeline: str) -> tuple[str, ...]:
    """The solver names of a pipeline such as `atcs->tabu`."""
    return tuple(pipeline.split("->"))


def _require_registered(names: Iterable[str]) -> None:
    for name in names:
        if not is_registered_solver(name):
            raise PydanticCustomError(
                "unknown_solver", "no solver is registered as {name}", {"name": name}
            )


def _require_campaign_support(names: Iterable[str]) -> None:
    refused = sorted(name for name in set(names) if not solver_honors_family_campaign(name))
    if refused:
        raise PydanticCustomError(
            "campaign_limit_unsupported",
            "constraints.max_family_campaign cannot be kept by: {names}",
            {"names": ", ".join(refused)},
        )


class _Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ObjectiveSettings(_Settings):
    """What a good plan is, and how much each customer tier counts."""

    goal: ObjectiveSpec = _ENGINE.objective
    load_weights: LoadWeights | None = None
    menu_axes: MenuAxes = _ENGINE.menu_axes
    tier_weights: dict[int, float] = Field(default_factory=lambda: dict(_ENGINE.class_weights))
    customer_tiers: dict[Id, WeightClass] = Field(default_factory=dict, max_length=MAX_ENTRIES)
    default_tier: WeightClass = _ERP.default_class
    stock_tier: WeightClass = _ERP.stock_class
    rush_tier: WeightClass = _ERP.rush_class
    expedite_tier: WeightClass = 4
    material_order: MaterialOrder = _ERP.material_order
    """Who gets scarce material first: the earliest due date, or the higher tier."""
    robustness_load_targets: tuple[float, ...] = _ENGINE.robustness_load_targets

    @model_validator(mode="after")
    def _engine_accepts(self) -> Self:
        """The engine's own rules on weights and targets, checked when the policy is made."""
        SchedulingProfile(
            class_weights=self.tier_weights, robustness_load_targets=self.robustness_load_targets
        )
        return self


class RescheduleSettings(_Settings):
    """Which events change a released plan, and how much of it may move."""

    on_machine_down: Reaction = "replan"
    on_rush: RushReaction = "insert"
    on_scrap: Reaction = "replan"
    on_late_outside: Reaction = "replan"
    on_periodic: Reaction = "replan"
    min_down_minutes: Minutes = 0.0
    min_scrap_percent: Percent = 0.0
    min_outside_late_hours: Hours = 0.0
    every_hours: Hours = 0.0
    """Hours between periodic replans. 0 replans on every periodic event."""
    frozen_hours: Hours = 0.0
    """Work of the released plan that starts this soon keeps its place. 0 freezes nothing."""
    frozen_tolerance_minutes: Minutes = 0.0
    churn_weight: Ratio = _ENGINE.churn_weight
    max_churn_percent: Percent | None = None
    over_limit: Literal["flag", "keep_previous"] = "flag"
    max_degradation: Ratio = 0.05
    warm_rule: Id = "atcs"
    improver: Id = "tabu"

    @field_validator("improver")
    @classmethod
    def _registered(cls, name: str) -> str:
        _require_registered((name,))
        return name


class Budgets(_Settings):
    """Seconds each job may spend solving, its drum step included."""

    daily: Budget = _ENGINE.time_budget_seconds
    what_if: Budget = _ENGINE.time_budget_seconds
    reschedule: Budget = _ENGINE.time_budget_seconds


class SolverSettings(_Settings):
    """Which solvers do each job. Several pipelines compete and the best plan wins."""

    daily: Pipelines = _ENGINE.default_portfolio
    drum: tuple[Pipeline, ...] = Field(default=(), max_length=MAX_SOLVERS)
    what_if: Pipelines = _ENGINE.default_portfolio
    reschedule: Pipelines = (RESCHEDULE, *_ENGINE.default_portfolio)
    budget_seconds: Budgets = Budgets()
    drum_share: float = Field(default=DRUM_SHARE, gt=0, lt=1)
    """Share of the budget that the drum step may use."""
    workers: int = Field(default=_ENGINE.workers, ge=1, le=16)
    params: MethodParams = Field(default_factory=dict, max_length=MAX_SOLVERS)
    tie_break: Literal["op_id", "due", "release", "weight"] = "op_id"
    learning: Literal["off", "table"] = "off"
    id_order: IdOrder = Field(default="text", exclude_if=lambda value: value == "text")
    """How the last tie reads the order numbers: `number` puts WO-9 before WO-10."""

    @model_validator(mode="after")
    def _solvers_exist_and_fit(self) -> Self:
        used = self.names()
        if LATEST_FINISH in used or LATEST_FINISH in self.params:
            raise PydanticCustomError(
                "setting_given_twice",
                "ask for a backward plan with flow_control.loading, not with the solver {name}",
                {"name": LATEST_FINISH},
            )
        _require_registered((*sorted(used), *sorted(self.params)))
        repeated = sorted(set(RESCHEDULE_SETTINGS) & set(self.params.get(RESCHEDULE, {})))
        if repeated:
            raise PydanticCustomError(
                "setting_given_twice",
                "set {names} in the reschedule section, not in solver params",
                {"names": ", ".join(repeated)},
            )
        for name, given in self.params.items():
            for setting in sorted({"tie_break", "id_order"} & set(given)):
                raise PydanticCustomError(
                    "setting_given_twice",
                    "set {setting} in the solvers section, not in the params of {name}",
                    {"setting": setting, "name": name},
                )
        if self.tie_break != "op_id" and not any(map(solver_accepts_tie_break, used)):
            raise PydanticCustomError(
                "tie_break_unsupported", "tie_break needs a dispatch solver in one of the jobs"
            )
        if self.learning == "table" and ATCS not in used:
            raise PydanticCustomError(
                "learning_unsupported", "learning needs the atcs solver in one of the jobs"
            )
        return self

    def names(self) -> frozenset[str]:
        """Every solver named in any job."""
        pipelines = (*self.daily, *self.drum, *self.what_if, *self.reschedule)
        return frozenset(stage for pipeline in pipelines for stage in stages(pipeline))


class ConstraintSettings(_Settings):
    """What a plan may use and what it must respect."""

    overtime: StrictBool = _ERP.use_overtime
    alternate_machines: StrictBool = True
    alternate_penalty_minutes: Minutes = 10.0
    max_family_campaign: int | None = Field(default=None, ge=1, le=100_000)
    outside_vendor_swap: Literal["never", "when_faster"] = "never"
    drum_center: Id | None = None
    queue_time: StrictBool = Field(default=True, exclude_if=lambda value: value is True)
    """Whether a step waits out its standard queue time, besides the queue in the plan itself."""


class SetupSettings(_Settings):
    """The shop's changeovers: what puts work in one setup family, and what a change costs."""

    family_param: Id | None = None
    """The setup parameter of a step that names its family."""
    functions: dict[Id, SetupFunction] = Field(default_factory=dict, max_length=MAX_ENTRIES)
    """Work center to its setup function."""


class HorizonSettings(_Settings):
    """How far ahead to plan, and how dates and shift ends are read."""

    days: int = Field(default=_ERP.horizon_days, ge=1, le=MAX_HORIZON_DAYS)
    hard: StrictBool = _ERP.hard_horizon
    due_at: Literal["end_of_day", "start_of_day"] = _ERP.due_at
    shortage: Literal["flag", "hold"] = _ERP.shortage_policy
    po_grace_hours: Hours = 24.0
    shift_crossing: ShiftCrossing = _ERP.shift_crossing_default
    batch_shift_crossing: ShiftCrossing = _ERP.batch_shift_crossing
    keep_past_release: StrictBool = Field(default=False, exclude_if=lambda value: value is False)
    """Whether `fifo` reads the true release dates. False counts every past date as now."""
    look_back_days: int = Field(
        default=0, ge=0, le=MAX_CALENDAR_DAYS, exclude_if=lambda value: value == 0
    )
    """Days of open time before now, to work out the start an overdue order needed."""
    whole_seconds: StrictBool = Field(default=False, exclude_if=lambda value: value is False)
    """Whether each duration rounds up to a whole second."""


class FlowControlSettings(_Settings):
    """How work is let onto the floor.

    The buffer is time before the due date: `buffer_ratio` times the work time of the route, or
    a fixed `shipping_buffer_hours` of working time. An order's own ratio wins over both.
    `constraint_buffer_hours` is the working time in front of the drum, for the rope.
    """

    release_rule: ReleaseRule = Field(
        default="at_order", exclude_if=lambda value: value == "at_order"
    )
    """`buffer_gate` starts no unreleased order before its latest start less the buffer.
    `rope` counts back from its planned start at `constraints.drum_center`."""
    loading: Loading = "forward"
    """`backward_then_forward` plans each order as late as its due date allows, and one that
    would have to start in the past forward from now."""
    buffer_ratio: float | None = Field(
        default=None,
        gt=0,
        le=MAX_BUFFER_RATIO,
        allow_inf_nan=False,
        exclude_if=lambda value: value is None,
    )
    shipping_buffer_hours: float | None = Field(
        default=None,
        gt=0,
        le=MAX_HOURS,
        allow_inf_nan=False,
        exclude_if=lambda value: value is None,
    )
    constraint_buffer_hours: float | None = Field(
        default=None,
        gt=0,
        le=MAX_HOURS,
        allow_inf_nan=False,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def _one_buffer(self) -> Self:
        if self.buffer_ratio is not None and self.shipping_buffer_hours is not None:
            raise PydanticCustomError(
                "setting_given_twice",
                "set the buffer with buffer_ratio or with shipping_buffer_hours, not both",
            )
        return self


NO_FLOW_CONTROL = FlowControlSettings()


class StockLimits(_Settings):
    """When the stock pictures and the race report call something low, long or worth a look."""

    low_cover_days: Days | None = None
    high_cover_days: Days | None = None
    long_check_days: int | None = Field(default=None, ge=1)
    touchy_spread: Ratio | None = None
    late_gain_share: Share | None = None
    more_stock_ratio: Ratio | None = None
    runs_short_share: Share | None = None
    end_stock_ratio: Ratio | None = None


class RunReportLimits(_Settings):
    """When the run and sweep reports call an order late or a work center busy."""

    late_chance: Share | None = None
    risk_chance: Share | None = None
    choke_busy: Share | None = None
    next_busy: Share | None = None
    many_late_on_time: Share | None = None
    """The report reads "many late" when the share of orders on time is under this."""
    small_gain: Share | None = None


class ForecastAlertLimits(_Settings):
    """When a process forecast calls open jobs late."""

    late_chance: Share | None = None
    risk_chance: Share | None = None
    many_late_share: Share | None = None
    """The forecast reads "many late" when more than this share of the jobs is likely late."""


class AlertSettings(_Settings):
    """When the reports raise a flag. None means that the policy does not set the limit.

    An unset limit comes from the project, or else from the engine; see `alert_records`.
    """

    stock: StockLimits = StockLimits()
    run_report: RunReportLimits = RunReportLimits()
    forecast: ForecastAlertLimits = ForecastAlertLimits()


NO_ALERTS = AlertSettings()


class SchedulingPolicy(_Settings):
    """One named, versioned set of scheduling choices."""

    schema_version: Literal["twinflow.policy/1"] = "twinflow.policy/1"
    id: Id
    version: int = Field(ge=1)
    objective: ObjectiveSettings = ObjectiveSettings()
    reschedule: RescheduleSettings = RescheduleSettings()
    solvers: SolverSettings = SolverSettings()
    constraints: ConstraintSettings = ConstraintSettings()
    setups: SetupSettings = SetupSettings()
    horizon: HorizonSettings = HorizonSettings()
    # The default policy's digest is frozen, so a later field stays out at its default.
    alerts: AlertSettings = Field(default=NO_ALERTS, exclude_if=lambda value: value == NO_ALERTS)
    flow_control: FlowControlSettings = Field(
        default=NO_FLOW_CONTROL, exclude_if=lambda value: value == NO_FLOW_CONTROL
    )

    @property
    def gates_release(self) -> bool:
        """Whether a plan holds unreleased orders until a release date."""
        return self.flow_control.release_rule != "at_order"

    @property
    def rope_drum(self) -> str | None:
        """The drum that release is tied to; None without the rope."""
        return self.constraints.drum_center if self.flow_control.release_rule == "rope" else None

    @property
    def plans_backward(self) -> bool:
        return self.flow_control.loading == "backward_then_forward"

    def backward_rule(self, job: Job) -> str:
        """The one dispatch rule of the job's solvers, for `latest_finish`."""
        pipelines: tuple[str, ...] = getattr(self.solvers, job)
        if pipelines == (BASELINE,):
            return "edd"
        rules = {solver.name for solver in available_solvers() if solver.family == "dispatch"}
        if len(pipelines) != 1 or pipelines[0] not in rules:
            raise PydanticCustomError(
                "loading_unsupported",
                "flow_control.loading = backward_then_forward needs one rule in solvers.{job}, "
                "one of: {rules}",
                {"job": job, "rules": ", ".join(sorted(rules))},
            )
        return pipelines[0]

    @model_validator(mode="after")
    def _sections_agree(self) -> Self:
        self._loading_fits()
        if self.flow_control.release_rule == "rope" and self.constraints.drum_center is None:
            raise PydanticCustomError(
                "drum_center_missing",
                "flow_control.release_rule = rope needs constraints.drum_center",
            )
        if self.constraints.drum_center is not None and not self.solvers.drum:
            raise PydanticCustomError(
                "drum_solvers_missing", "constraints.drum_center needs solvers.drum"
            )
        if self.constraints.max_family_campaign is not None:
            if self.setups.family_param is None:
                raise PydanticCustomError(
                    "setup_family_missing",
                    "constraints.max_family_campaign needs setups.family_param",
                )
            inserts = {RUSH_INSERT} if self.reschedule.on_rush == "insert" else set()
            backward = {LATEST_FINISH} if self.plans_backward else set()
            _require_campaign_support(self.solvers.names() | inserts | backward)
        return self

    def _loading_fits(self) -> None:
        """The solvers that will run can keep the loading and both tie settings."""
        solvers = self.solvers
        if self.plans_backward:
            self.backward_rule("daily")
            self.backward_rule("what_if")
            if solvers.tie_break != "op_id":
                raise PydanticCustomError(
                    "tie_break_unsupported",
                    "a backward plan cannot keep solvers.tie_break; ties go by solvers.id_order",
                )
        elif solvers.id_order != "text":
            daily = {stage for pipeline in solvers.daily for stage in stages(pipeline)}
            if not any(map(solver_accepts_id_order, daily)):
                raise PydanticCustomError(
                    "id_order_unsupported",
                    "solvers.id_order needs a dispatch solver in solvers.daily",
                )


class PolicyRef(_Settings):
    """Which policy an answer was made under."""

    id: str
    version: int
    digest: str


def policy_ref(policy: SchedulingPolicy) -> PolicyRef:
    """The policy's id, version and SHA-256 digest of its canonical JSON."""
    text = json.dumps(
        policy.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    digest = hashlib.sha256(text.encode()).hexdigest()
    return PolicyRef(id=policy.id, version=policy.version, digest=digest)


def resolve(policy: str | SchedulingPolicy | Mapping[str, Any]) -> SchedulingPolicy:
    """The policy for a preset name, a policy or its JSON form; `PolicyError` otherwise."""
    if isinstance(policy, SchedulingPolicy):
        return policy
    if isinstance(policy, str):
        if policy not in PRESETS:
            known = ", ".join(sorted(PRESETS))
            raise PolicyError("unknown_policy", f"unknown policy {policy!r}; presets: {known}")
        return PRESETS[policy]
    try:
        return SchedulingPolicy.model_validate(policy)
    except ValidationError as error:
        found = "; ".join(
            f"{'.'.join(str(part) for part in detail['loc']) or 'policy'}: {detail['type']}"
            for detail in error.errors()
        )
        raise PolicyError("invalid_policy", f"invalid policy: {found}") from None


PRESETS: Mapping[str, SchedulingPolicy] = MappingProxyType(
    {
        "default": SchedulingPolicy(id="default", version=1),
        "due_date_basic": SchedulingPolicy(
            id="due_date_basic", version=1, solvers=SolverSettings(daily=("edd",))
        ),
        "optimized_drum": SchedulingPolicy(
            id="optimized_drum",
            version=1,
            objective=ObjectiveSettings(
                goal=Lexicographic(
                    levels=(LexicographicLevel(kind=ObjectiveKind.WEIGHTED_TARDINESS),)
                )
            ),
            solvers=SolverSettings(
                daily=("edd",), drum=("ortools", "atcs->beam"), what_if=("atcs->tabu",)
            ),
        ),
        "protected_flow": SchedulingPolicy(
            id="protected_flow",
            version=1,
            flow_control=FlowControlSettings(release_rule="buffer_gate"),
        ),
    }
)
"""Ready-made policies, by id.

`protected_flow` still needs the plant's own buffer: a ratio or fixed hours.
`optimized_drum` still needs the plant's `constraints.drum_center`. `ortools` cannot plan work
that pauses at a shift end; there `atcs->beam` places the drum, and the answer says so.
"""
