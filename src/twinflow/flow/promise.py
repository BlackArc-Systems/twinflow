"""`promise()`: a date for a part that nobody has ordered yet, from the planned load of the drum."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from twinflow.erp.build import find_routing
from twinflow.erp.quotes import Material, missing_material, quote_route
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import (
    PLACES,
    SECONDS_PER_HOUR,
    Evidence,
    Issue,
    PlanAnswer,
    PlantClock,
    Source,
    erp_issues,
    number_text,
    quotient_text,
    source_for,
)
from twinflow.flow.buffer_gate import buffer_settings, invalid_ratios, missing_ratios
from twinflow.flow.compile import to_profile
from twinflow.flow.plan import PolicyInput, run_job, unknown_drum_issue
from twinflow.flow.policy import resolve
from twinflow.scheduling import (
    BufferRatioMissing,
    Override,
    SchedulingProfile,
    SolveRequest,
    UnknownDrum,
    center_loads,
    drum_lanes,
    promise_date,
    rope_settings,
)

NEVER_PAUSES = (
    "a step may not pause at a closed time (horizon.shift_crossing or batch_shift_crossing = "
    "forbid), and the date does not count that, so it can be early"
)


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BusyCenter(_Record):
    """A center on the route with more than 85 percent of its open time taken up to the date.

    The date counts it as free, so it is in doubt. `load` is a share; None: it is never open.
    """

    center: str
    load: str | None


class PromiseAnswer(_Record):
    """`earliest` is the planned finish, and `date` adds half of the buffer.

    `limiting_center` is the drum, with `drum_start` the start of the work there. Both are None
    for a part that does not visit it.
    """

    status: Literal["answered", "refused"]
    item: str | None = None
    routing: str | None = None
    date: str | None = None
    earliest: str | None = None
    buffer_hours: str | None = None
    limiting_center: str | None = None
    drum_start: str | None = None
    drum_hours: str | None = None
    busy_centers: tuple[BusyCenter, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


def promise(
    snapshot: ErpSnapshot,
    quantity: float,
    policy: PolicyInput = "default",
    *,
    item: str | None = None,
    routing: str | None = None,
    buffer_ratio: float | None = None,
    previous_plan: PlanAnswer | None = None,
    overrides: Sequence[Override] = (),
    k_table: BaseModel | None = None,
    seed: int = 0,
    buffer_ratios: Mapping[str, float] | None = None,
) -> PromiseAnswer:
    """When `quantity` of a part can be done, in the first gap that the plan leaves at the drum.

    Give `item`, `routing` or both. An item alone takes its routing with the smallest id.
    `buffer_ratio` is the part's own. The other arguments are those of `plan`, which this plans.
    """
    chosen = resolve(policy)
    planned = run_job(
        snapshot,
        chosen,
        "daily",
        previous=previous_plan,
        overrides=overrides,
        k_table=k_table,
        seed=seed,
        buffer_ratios=buffer_ratios,
    )
    inputs = {
        "plan": planned.source.run_id,
        "item": item,
        "routing": routing,
        "quantity": quantity,
        "buffer_ratio": buffer_ratio,
    }
    source = source_for(snapshot, chosen, "promise", inputs)

    def refused(issues: Iterable[Issue]) -> PromiseAnswer:
        return PromiseAnswer(
            status="refused", item=item, routing=routing, issues=tuple(issues), source=source
        )

    drum = chosen.constraints.drum_center
    if drum is None:
        message = "a promise date needs the slowest center; set constraints.drum_center"
        return refused([_issue("drum_center_missing", message)])
    if not (math.isfinite(quantity) and quantity > 0):
        return refused([_issue("quantity_invalid", "the quantity must be above 0")])
    if item is None and routing is None:
        return refused([_issue("part_missing", "give an item or a routing")])
    name = item or routing or ""
    invalid = invalid_ratios(None if buffer_ratio is None else {name: buffer_ratio})
    if invalid:
        return refused(invalid)
    route = find_routing(snapshot, item, routing)
    if route is None:
        return refused([_issue("no_routing", "there is no such standard routing", name)])
    if planned.evidence is None:
        return refused(planned.issues)
    evidence = planned.evidence
    erp = to_profile(chosen).erp
    problem = evidence.compiled.problem
    quote = quote_route(snapshot, erp, problem, route, quantity, drum, buffer_ratio)
    if isinstance(quote, tuple):
        return refused(erp_issues(quote))
    if quote.visits_drum and not quote.drum_speeds:
        message = f"no active machine of {drum} can do all the drum work of the part"
        return refused([_issue("no_common_drum_machine", message, drum)])
    try:
        lanes = drum_lanes(problem, evidence.schedule, drum, quote.drum_speeds)
    except UnknownDrum as unknown:
        return refused([unknown_drum_issue(unknown)])
    able = [lane for lane in lanes if lane.machine_id in quote.drum_speeds]
    settings = rope_settings(buffer_settings(chosen), at_drum=False)
    try:
        found = promise_date(quote.job, able, settings, 0.0)
    except BufferRatioMissing:
        return refused(missing_ratios([name], "hard"))
    if found is None:
        message = "the calendars end before the part is done; raise horizon.days"
        return refused([_issue("promise_after_calendar", message, name)])
    clock = PlantClock.of(snapshot)
    issues = _material_issues(
        missing_material(snapshot, erp, route, quantity), route.item_id, clock
    )
    if quote.never_pauses:
        issues.append(_issue("promise_can_be_early", NEVER_PAUSES, name, "soft"))
    others = set(quote.centers) - {drum}
    return PromiseAnswer(
        status="answered",
        item=route.item_id,
        routing=route.id,
        date=clock.text(found.date),
        earliest=clock.text(found.earliest),
        buffer_hours=_hours(found.buffer_seconds),
        limiting_center=found.limiting_center,
        drum_start=None if found.drum_start is None else clock.text(found.drum_start),
        drum_hours=None if found.drum_start is None else _hours(found.drum_seconds),
        busy_centers=_busy_centers(evidence, found.date, others),
        issues=tuple(issues),
        source=source,
    )


def _busy_centers(evidence: Evidence, until: float, centers: set[str]) -> tuple[BusyCenter, ...]:
    # The overrides are already in the compiled problem.
    request = SolveRequest(
        schema_version="2.0", problem=evidence.compiled.problem, profile=SchedulingProfile()
    )
    return tuple(
        BusyCenter(
            center=load.center_id,
            load=number_text(load.share) if math.isfinite(load.share) else None,
        )
        for load in center_loads(request, until)
        if load.over_limit and load.center_id in centers
    )


def _material_issues(material: Material, made: str, clock: PlantClock) -> list[Issue]:
    """What the date leaves out. It stays as it is."""
    issues = []
    if not material.has_bill:
        message = f"{made} has no bill of material, so its material was not checked"
        issues.append(_issue("material_not_checked", message, made, "soft"))
    for need in material.missing:
        if need.ready is None:
            message = f"no stock or purchase order covers {need.item}; the date does not count it"
        else:
            message = (
                f"{need.item} is not in stock until {clock.text(need.ready)}; "
                "the date does not count it"
            )
        issues.append(_issue(need.reason, message, need.item, "soft"))
    for item in material.other_units:
        message = f"the bill of material counts {item} in another unit than stock; not checked"
        issues.append(_issue("material_unit_differs", message, item, "soft"))
    return issues


def _hours(seconds: float) -> str:
    return quotient_text(seconds, SECONDS_PER_HOUR, PLACES)


def _issue(
    code: str, message: str, record: str | None = None, severity: Literal["hard", "soft"] = "hard"
) -> Issue:
    return Issue(code=code, severity=severity, message=message, record=record)
