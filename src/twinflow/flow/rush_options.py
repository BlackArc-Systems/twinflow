"""`rush_options()`: what each way to take a rush order does to the shop. Nothing is saved.

The snapshot already holds the rush order. The base is the same shop without it, and every
option is planned and compared with that base:

- `OvertimeShift`: take the order, and open one more shift at a work center.
- `PushOrders`: take the order, and start other orders no earlier than a given time.
- `Decline`: do not take the order. This is the base itself.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from twinflow.erp.schema import ErpSnapshot, OvertimeWindow
from twinflow.erp.shop_changes import with_overtime_shift, without_order
from twinflow.flow.answers import (
    DECIMALS,
    PLACES,
    SECONDS_PER_HOUR,
    Issue,
    PlanAnswer,
    Source,
    number_text,
    quotient_text,
    source_for,
)
from twinflow.flow.plan import PolicyInput, run_job
from twinflow.flow.policy import SchedulingPolicy, resolve
from twinflow.flow.scenarios import check_names
from twinflow.scheduling import HoldOverride, Id, PlanFigures, plan_figures

MAX_OPTIONS = 3
NOT_STARTED = ("planned", "released")


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OvertimeShift(_Record):
    """One more shift on `day` at `center`. An end at or before the start is on the next day."""

    kind: Literal["overtime"] = "overtime"
    name: Id
    center: Id
    day: dt.date
    window: OvertimeWindow


class PushOrders(_Record):
    """`orders` start no earlier than `until`."""

    kind: Literal["push"] = "push"
    name: Id
    orders: tuple[Id, ...] = Field(min_length=1, max_length=100)
    until: AwareDatetime


class Decline(_Record):
    kind: Literal["decline"] = "decline"
    name: Id


RushOption = Annotated[OvertimeShift | PushOrders | Decline, Field(discriminator="kind")]


class ShopFigures(_Record):
    """What a plan comes to. Hours are time worked, as decimal strings.

    `overtime_pay_hours` is overtime times the price of its window, so times an hourly wage it is
    the overtime cost. `constraint_hours` is the work at the constraint center: more of it than
    in the base is throughput won. It is None when no center is known.
    """

    late_jobs: str
    on_time_percent: str | None
    overtime_hours: str
    overtime_pay_hours: str
    constraint_hours: str | None


class RushOptionResult(_Record):
    """`turned_late` are the orders late here and not in the base, the rush order included.

    `delta` is this plan minus the base; None when the option has no plan (see `plan.issues`).
    """

    name: str
    kind: str
    plan: PlanAnswer
    rush_finish: str | None
    turned_late: tuple[str, ...]
    delta: ShopFigures | None


class RushAnswer(_Record):
    """`base` is the shop without the rush order. A refused answer has only issues."""

    status: Literal["answered", "refused"]
    rush: str
    base: PlanAnswer | None = None
    base_figures: ShopFigures | None = None
    options: tuple[RushOptionResult, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


def rush_options(
    snapshot: ErpSnapshot,
    rush: str,
    options: Sequence[RushOption],
    policy: PolicyInput = "default",
    *,
    constraint_center: str | None = None,
    k_table: BaseModel | None = None,
    seed: int = 0,
    buffer_ratios: Mapping[str, float] | None = None,
) -> RushAnswer:
    """Plan the shop without `rush` and once for each option, all with `solvers.what_if`.

    `constraint_center` is the center whose hours count as throughput; without it, the drum
    center of the policy.
    """
    chosen = resolve(policy)
    check_names(options, MAX_OPTIONS)
    center = constraint_center or chosen.constraints.drum_center

    def planned(shop: ErpSnapshot, holds: Sequence[HoldOverride] = ()) -> PlanAnswer:
        return run_job(
            shop,
            chosen,
            "what_if",
            overrides=holds,
            k_table=k_table,
            seed=seed,
            buffer_ratios=buffer_ratios,
            rushes=(rush,),
        )

    def answered(base: PlanAnswer | None, plans: Sequence[PlanAnswer] = ()) -> Source:
        inputs = {
            "rush": rush,
            "constraint_center": center,
            "options": [option.model_dump(mode="json") for option in options],
            "plans": [plan.source.run_id for plan in (base, *plans) if plan is not None],
        }
        return source_for(snapshot, chosen, "rush_options", inputs)

    wrong = _wrong(snapshot, rush, options, center, chosen)
    if wrong:
        return RushAnswer(status="refused", rush=rush, issues=tuple(wrong), source=answered(None))
    base = planned(without_order(snapshot, rush))
    before = _figures(base, center)
    if before is None:
        return RushAnswer(status="refused", rush=rush, issues=base.issues, source=answered(base))
    results = []
    for option in options:
        if isinstance(option, Decline):
            plan = base
        elif isinstance(option, OvertimeShift):
            plan = planned(with_overtime_shift(snapshot, option.center, option.day, option.window))
        else:
            plan = planned(snapshot, _holds(snapshot, option, rush))
        results.append(_result(option, plan, rush, before, _figures(plan, center)))
    return RushAnswer(
        status="answered",
        rush=rush,
        base=base,
        base_figures=_texts(before),
        options=tuple(results),
        source=answered(base, [result.plan for result in results]),
    )


def _wrong(
    snapshot: ErpSnapshot,
    rush: str,
    options: Sequence[RushOption],
    center: str | None,
    policy: SchedulingPolicy,
) -> list[Issue]:
    """Every reason why the question has no true answer."""
    orders = {order.id: order for order in snapshot.production_orders}
    centers = {known.id for known in snapshot.work_centers}
    found = []

    def refuse(code: str, message: str, record: str) -> None:
        found.append(Issue(code=code, severity="hard", message=message, record=record))

    order = orders.get(rush)
    if order is None:
        refuse("order_not_found", f"there is no order {rush}", rush)
    elif (
        order.hold
        or order.status not in NOT_STARTED
        or any(step.status != "pending" for step in order.operations)
    ):
        message = f"{rush} has started, is on hold or is closed, so it is no new rush order"
        refuse("rush_not_new", message, rush)
    if center is not None and center not in centers:
        refuse("center_not_found", f"there is no work center {center}", center)
    for option in options:
        if isinstance(option, OvertimeShift):
            if option.center not in centers:
                message = f"there is no work center {option.center}"
                refuse("center_not_found", message, option.center)
            if not policy.constraints.overtime:
                message = "the policy has constraints.overtime off, so a shift would change nothing"
                refuse("overtime_off", message, option.name)
        if isinstance(option, PushOrders):
            for number in option.orders:
                if number not in orders:
                    refuse("order_not_found", f"there is no order {number}", number)
                elif number == rush:
                    refuse("rush_pushed", f"{rush} cannot be pushed for itself", rush)
            if option.until <= snapshot.as_of:
                message = "push orders to a time after now, or nothing changes"
                refuse("push_in_past", message, option.name)
    return found


def _holds(snapshot: ErpSnapshot, option: PushOrders, rush: str) -> list[HoldOverride]:
    until = (option.until - snapshot.as_of).total_seconds()
    return [
        HoldOverride(
            id=f"push:{number}",
            fact_ref=rush,
            reason=f"pushed for {rush}",
            hardness="hard",
            job_id=number,
            until=until,
        )
        for number in dict.fromkeys(option.orders)
    ]


def _figures(plan: PlanAnswer, center: str | None) -> PlanFigures | None:
    evidence = plan.evidence
    return None if evidence is None else plan_figures(evidence.compiled, evidence.schedule, center)


def _result(
    option: RushOption,
    plan: PlanAnswer,
    rush: str,
    before: PlanFigures,
    after: PlanFigures | None,
) -> RushOptionResult:
    finishes = [dt.datetime.fromisoformat(row.finish) for row in plan.rows if row.order == rush]
    return RushOptionResult(
        name=option.name,
        kind=option.kind,
        plan=plan,
        rush_finish=max(finishes).isoformat() if finishes else None,
        turned_late=() if after is None else tuple(o for o in after.late if o not in before.late),
        delta=None if after is None else _minus(_texts(after), _texts(before)),
    )


def _texts(figures: PlanFigures) -> ShopFigures:
    share, center = figures.on_time_share, figures.center_seconds
    return ShopFigures(
        late_jobs=str(len(figures.late)),
        on_time_percent=None if share is None else number_text(share * 100),
        overtime_hours=_hours(figures.overtime_seconds),
        overtime_pay_hours=_hours(figures.overtime_pay_seconds),
        constraint_hours=None if center is None else _hours(center),
    )


def _hours(seconds: float) -> str:
    return quotient_text(seconds, SECONDS_PER_HOUR, PLACES)


def _minus(after: ShopFigures, before: ShopFigures) -> ShopFigures:
    """Each figure as text minus text, so that the three numbers a person sees always agree."""
    old = before.model_dump()
    return ShopFigures(
        **{
            name: None
            if value is None or old[name] is None
            else str(DECIMALS.subtract(Decimal(value), Decimal(old[name])))
            for name, value in after.model_dump().items()
        }
    )
