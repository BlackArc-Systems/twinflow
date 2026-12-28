"""`plan()`: build the problem, run the solvers the policy names, return a verified plan."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, cast

from pydantic import BaseModel

from twinflow.application.portfolio_port import (
    CandidateLike,
    PortfolioResultLike,
    k_lookup_for,
    load_k_table_model,
    load_portfolio_api,
)
from twinflow.erp.build import BuildResult, build_problem_from_erp, due_after_calendar
from twinflow.erp.release_gate import DrumStarts
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import (
    Evidence,
    Issue,
    PlanAnswer,
    PlantClock,
    Source,
    engine_issues,
    engine_previous_plan,
    erp_issues,
    far_due_issue,
    late_orders,
    moved_orders,
    number_text,
    plan_rows,
    refused,
    released_steps,
    source_for,
    swapped_vendors,
)
from twinflow.flow.buffer_gate import (
    invalid_ratios,
    planned_drum_starts,
    ratio_inputs,
    with_release_gate,
)
from twinflow.flow.compile import plans_drum_first, to_profile, with_campaign_limit
from twinflow.flow.policy import RESCHEDULE, Job, SchedulingPolicy, resolve
from twinflow.scheduling import (
    Override,
    SolveRequest,
    UnknownDrum,
    apply_overrides,
    solve_with_drum,
)

DRUM = "drum"
PolicyInput = str | SchedulingPolicy | Mapping[str, Any]


def plan(
    snapshot: ErpSnapshot,
    policy: PolicyInput = "default",
    *,
    previous_plan: PlanAnswer | None = None,
    overrides: Sequence[Override] = (),
    k_table: BaseModel | None = None,
    seed: int = 0,
    buffer_ratios: Mapping[str, float] | None = None,
) -> PlanAnswer:
    """The daily plan.

    With `previous_plan`, the frozen window and churn weight apply to it. `overrides` are a
    planner's own orders to the engine, such as an expedite; they go to it unchanged.
    `buffer_ratios` maps an order to its own buffer ratio, for the release gate.
    """
    return run_job(
        snapshot,
        resolve(policy),
        "daily",
        previous=previous_plan,
        overrides=overrides,
        k_table=k_table,
        seed=seed,
        buffer_ratios=buffer_ratios,
    )


def run_job(
    snapshot: ErpSnapshot,
    policy: SchedulingPolicy,
    job: Job,
    *,
    previous: PlanAnswer | None = None,
    pipelines: tuple[str, ...] | None = None,
    overrides: Sequence[Override] = (),
    k_table: BaseModel | None = None,
    seed: int = 0,
    buffer_ratios: Mapping[str, float] | None = None,
    rushes: Collection[str] = (),
    gated: bool = True,
) -> PlanAnswer:
    """Plan with the solvers of `job`, or with `pipelines` when the caller picked them.

    A daily plan and a what-if plan the drum first when the policy names one. Replans and rush
    inserts do not: planning the drum again from zero would move more released work.
    The release gate never holds the orders in `rushes`, and nothing at all without `gated`.

    The rope plans twice, each time with the whole budget: the first plan, without a gate, says
    when each order is at the drum, and the second one holds the orders until their dates.
    """
    profile = to_profile(policy, job, revising=previous is not None)
    build = build_problem_from_erp(snapshot, profile)
    inputs: dict[str, Any] = {
        "snapshot": build.snapshot_digest,
        "job": job,
        "pipelines": pipelines,
        "previous": previous.model_dump(mode="json") if previous else None,
        "k_table": k_table.model_dump(mode="json") if k_table else None,
        "overrides": [override.model_dump(mode="json") for override in overrides],
        "seed": seed,
        **ratio_inputs(buffer_ratios),
    }
    if policy.gates_release and rushes:
        inputs["rushes"] = sorted(rushes)
    source = source_for(snapshot, policy, job, inputs)
    refusal = _refusal(policy, build, previous, k_table, buffer_ratios)
    if refusal or build.request is None:
        return refused(refusal, source)
    if policy.plans_backward and job != RESCHEDULE:
        far = due_after_calendar(snapshot, profile.erp, build.request.problem)
        if far:
            return refused([far_due_issue(due) for due in far], source)
    request = with_campaign_limit(build.request, policy)
    if overrides:
        given = (*request.overrides, *overrides)
        request = request.model_copy(update={"overrides": given})
    if previous is not None:
        update = {"previous_plan": engine_previous_plan(previous, PlantClock.of(snapshot))}
        request = request.model_copy(update=update)
    delays, ungated = build.delays, list[Issue]()
    if policy.gates_release and gated:
        starts: DrumStarts = {}
        if policy.rope_drum is not None:
            first = run_job(
                snapshot,
                policy,
                job,
                previous=previous,
                pipelines=pipelines,
                overrides=overrides,
                k_table=k_table,
                seed=seed,
                buffer_ratios=buffer_ratios,
                rushes=rushes,
                gated=False,
            )
            if first.evidence is None:
                return refused(first.issues, source)
            try:
                starts = planned_drum_starts(first.evidence, policy.rope_drum)
            except UnknownDrum as unknown:
                return refused([unknown_drum_issue(unknown)], source)
        request, delays, ungated = with_release_gate(
            snapshot, policy, profile.erp, request, delays, buffer_ratios, rushes, starts
        )
    learning = policy.solvers.learning == "table"
    k_lookup = k_lookup_for(k_table) if learning and k_table is not None else None
    drum = policy.constraints.drum_center
    if drum is not None and plans_drum_first(policy, job):
        drummed = solve_with_drum(
            request,
            drum,
            drum_pipelines=policy.solvers.drum,
            rest_pipelines=request.profile.default_portfolio,
            drum_share=policy.solvers.drum_share,
            seed=seed,
            k_lookup=cast(Any, k_lookup),
        )
        used = f":{drummed.drum_pipeline}" if drummed.drum_pipeline else ""
        source = source.model_copy(update={"method": f"{job}/{DRUM}{used}"})
        result: PortfolioResultLike = drummed
    else:
        api = load_portfolio_api()
        if api is None:
            return refused([_hard("portfolio_missing", "the portfolio is not installed")], source)
        result = api.solve_portfolio(request, seed=seed, pipelines=pipelines, k_lookup=k_lookup)
    build = build.model_copy(update={"delays": delays})
    return _answer(snapshot, policy, request, result, build, source, ungated)


def _refusal(
    policy: SchedulingPolicy,
    build: BuildResult,
    previous: PlanAnswer | None,
    k_table: BaseModel | None,
    buffer_ratios: Mapping[str, float] | None,
) -> list[Issue]:
    """Why no solver may run; empty when one may."""
    if build.request is None:
        return erp_issues(build.issues)
    if previous is not None and previous.status != "planned":
        return [_hard("previous_plan_refused", "the previous plan has no rows to start from")]
    if policy.solvers.learning == "table" and k_table is None:
        return [_hard("k_table_missing", "solvers.learning is table, and no k_table was given")]
    if k_table is not None and not _is_k_table(k_table):
        return [_hard("k_table_invalid", "k_table is not a K table")]
    return invalid_ratios(buffer_ratios)


def _is_k_table(table: BaseModel) -> bool:
    model = load_k_table_model()
    return model is not None and isinstance(table, model)


def unknown_drum_issue(unknown: UnknownDrum) -> Issue:
    return Issue(
        code="unknown_drum_center", severity="hard", message=str(unknown), record=unknown.drum
    )


def _hard(code: str, message: str) -> Issue:
    return Issue(code=code, severity="hard", message=message)


def _answer(
    snapshot: ErpSnapshot,
    policy: SchedulingPolicy,
    request: SolveRequest,
    result: PortfolioResultLike,
    build: BuildResult,
    source: Source,
    ungated: Sequence[Issue],
) -> PlanAnswer:
    """The recommended candidate as an answer; without a verified one, only the issues.

    `ungated` names the orders that the release gate could not hold.
    """
    chosen = next((c for c in result.candidates if c.id == result.recommended), None)
    found = [*result.issues, *(issue for c in result.candidates for issue in c.issues)]
    if chosen is None or not chosen.verified:
        issues = (*engine_issues(found, "hard"), *erp_issues(build.issues), *ungated)
        return refused(issues, source)
    evidence = Evidence(
        compiled=apply_overrides(request),
        schedule=chosen.schedule,
        as_of=snapshot.as_of,
        plant_timezone=snapshot.plant_timezone,
        delays=build.delays,
    )
    return PlanAnswer(
        status="planned",
        rows=tuple(plan_rows(evidence)),
        late_orders=tuple(late_orders(evidence)),
        vendor_swaps=tuple(swapped_vendors(snapshot, policy, build.vendor_swaps)),
        released_from_frozen=tuple(released_steps(evidence)),
        moved_forward=tuple(moved_orders(evidence, policy.solvers.id_order)),
        metrics={str(kind): number_text(v) for kind, v in chosen.objective_values.items()},
        issues=(*engine_issues(found, "soft"), *erp_issues(build.issues), *ungated),
        source=source.model_copy(update={"method": f"{source.method}/{_solver(chosen)}"}),
        evidence=evidence,
    )


def _solver(candidate: CandidateLike) -> str:
    return "->".join(candidate.pipeline) or candidate.schedule.solver
