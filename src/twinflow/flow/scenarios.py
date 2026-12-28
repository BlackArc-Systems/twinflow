"""What-if: plan the same snapshot under other policies and compare each with the base."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import DECIMALS, PlanAnswer, Source, source_for
from twinflow.flow.compile import to_profile
from twinflow.flow.plan import PolicyInput, run_job
from twinflow.flow.policy import PolicyError, SchedulingPolicy, resolve
from twinflow.scheduling import Id, Override

MAX_SCENARIOS = 8


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Scenario(_Record):
    """A full policy, or changes to the base such as `{"constraints.overtime": false}`."""

    name: Id
    policy: str | SchedulingPolicy | None = None
    changes: dict[str, Any] = Field(default_factory=dict, max_length=100)

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if (self.policy is None) == (not self.changes):
            raise ValueError("give either a policy or changes")
        return self


class ScenarioResult(_Record):
    """One scenario's plan. `differences` is its metrics minus the base's.

    `same_as_base` is true when the scenario changes nothing that a what-if plan reads, such
    as `solvers.daily`.
    """

    name: str
    plan: PlanAnswer
    differences: dict[str, str]
    same_as_base: bool


class WhatIfAnswer(_Record):
    base: PlanAnswer
    scenarios: tuple[ScenarioResult, ...]
    source: Source


def what_if(
    snapshot: ErpSnapshot,
    base_policy: PolicyInput,
    scenarios: Sequence[Scenario],
    *,
    overrides: Sequence[Override] = (),
    k_table: BaseModel | None = None,
    seed: int = 0,
    buffer_ratios: Mapping[str, float] | None = None,
) -> WhatIfAnswer:
    """Plan the base and every scenario, each with its own `solvers.what_if`.

    All of them are planned under the same `overrides` and `buffer_ratios`.
    """
    base_choice = resolve(base_policy)
    check_names(scenarios, MAX_SCENARIOS)
    policies = [_scenario_policy(base_choice, scenario) for scenario in scenarios]

    def planned(policy: SchedulingPolicy) -> PlanAnswer:
        return run_job(
            snapshot,
            policy,
            "what_if",
            overrides=overrides,
            k_table=k_table,
            seed=seed,
            buffer_ratios=buffer_ratios,
        )

    base = planned(base_choice)
    results = []
    for scenario, policy in zip(scenarios, policies, strict=True):
        plan = planned(policy)
        results.append(
            ScenarioResult(
                name=scenario.name,
                plan=plan,
                differences=_differences(plan, base),
                same_as_base=_what_if_reads(policy) == _what_if_reads(base_choice),
            )
        )
    inputs = {
        "base": base.source.run_id,
        "scenarios": [(result.name, result.plan.source.run_id) for result in results],
    }
    source = source_for(snapshot, base_choice, "what_if", inputs)
    return WhatIfAnswer(base=base, scenarios=tuple(results), source=source)


class _Named(Protocol):
    @property
    def name(self) -> str: ...


def check_names(scenarios: Sequence[_Named], most: int) -> None:
    """At most `most` scenarios or options in one call, each with its own name."""
    if len(scenarios) > most:
        message = f"{len(scenarios)} scenarios; at most {most} in one call"
        raise PolicyError("too_many_scenarios", message)
    if len({scenario.name for scenario in scenarios}) != len(scenarios):
        raise PolicyError("duplicate_scenario", "every scenario needs its own name")


def _scenario_policy(base: SchedulingPolicy, scenario: Scenario) -> SchedulingPolicy:
    """The scenario's policy. Changes are checked like any policy, and errors name the scenario."""
    try:
        if scenario.policy is not None:
            return resolve(scenario.policy)
        data = base.model_dump(mode="json")
        for path, value in scenario.changes.items():
            section, _, setting = path.partition(".")
            settings = getattr(base, section, None)
            if not isinstance(settings, BaseModel) or setting not in type(settings).model_fields:
                raise PolicyError("unknown_setting", f"there is no policy setting {path!r}")
            # The dump leaves out a section or a setting that is at its default.
            data.setdefault(section, {})[setting] = value
        return resolve(data)
    except PolicyError as error:
        raise PolicyError(error.code, f"scenario {scenario.name!r}: {error}") from None


def _what_if_reads(policy: SchedulingPolicy) -> tuple[Any, ...]:
    """Everything a what-if plan takes from a policy; the drum settings count only with a drum,
    and the buffer only when the plan holds orders."""
    solvers, center = policy.solvers, policy.constraints.drum_center
    return (
        to_profile(policy, "what_if"),
        policy.constraints.max_family_campaign,
        solvers.learning,
        (center, solvers.drum, solvers.drum_share) if center is not None else None,
        policy.flow_control if policy.gates_release else None,
    )


def _differences(plan: PlanAnswer, base: PlanAnswer) -> dict[str, str]:
    """Scenario minus base for each metric both plans have."""
    return {
        name: str(DECIMALS.subtract(Decimal(value), Decimal(base.metrics[name])))
        for name, value in plan.metrics.items()
        if name in base.metrics
    }
