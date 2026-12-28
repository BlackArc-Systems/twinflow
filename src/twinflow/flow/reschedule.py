"""React to events on the floor: decide what to do, do it, then check how much moved."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import (
    Issue,
    PlanAnswer,
    PlantClock,
    StepRef,
    engine_previous_plan,
    number_text,
    refused,
    source_for,
)
from twinflow.flow.compile import move_tolerance
from twinflow.flow.plan import PolicyInput, run_job
from twinflow.flow.policy import RUSH_INSERT, RescheduleSettings, SchedulingPolicy, resolve
from twinflow.scheduling import Id, Override, churn_percent

Action = Literal["replan", "insert", "ignore"]
Outcome = Literal["new_plan", "needs_approval", "kept_previous", "unchanged", "refused"]
Amount = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MachineDown(_Record):
    kind: Literal["machine_down"] = "machine_down"
    machine: Id
    minutes: Amount


class Rush(_Record):
    """A rush order. The snapshot must already hold it."""

    kind: Literal["rush"] = "rush"
    order: Id


class Scrap(_Record):
    kind: Literal["scrap"] = "scrap"
    order: Id
    percent: Annotated[float, Field(ge=0, le=100)]


class LateOutside(_Record):
    """Work at an outside vendor that comes back `hours` late."""

    kind: Literal["late_outside"] = "late_outside"
    order: Id
    hours: Amount


class Periodic(_Record):
    kind: Literal["periodic"] = "periodic"
    hours_since_last_plan: Amount


Event = Annotated[MachineDown | Rush | Scrap | LateOutside | Periodic, Field(discriminator="kind")]


class Decision(_Record):
    """What to do about the events, and which setting said so."""

    action: Action
    reason: str


class ReactAnswer(_Record):
    """The plan to use after the events.

    `needs_approval` marks a new plan that moves more than the policy allows. `plan` is the
    released plan when nothing changes or the policy keeps it.
    """

    outcome: Outcome
    decision: Decision
    reason: str
    churn_percent: str | None = None
    released_from_frozen: tuple[StepRef, ...] = ()
    """Frozen steps that the new plan had to move, such as work on a machine that is down."""
    plan: PlanAnswer


def decide(events: Sequence[Event], policy: PolicyInput = "default") -> Decision:
    """The action for all `events` together, and why. No solver runs.

    Any event that asks for a replan makes one replan for all of them. Rush orders alone are
    inserted together. Events the policy ignores never change what the others ask for.
    """
    if not events:
        return Decision(action="ignore", reason="There are no events.")
    settings = resolve(policy).reschedule
    verdicts = [_verdict(event, settings) for event in events]
    actions = [action for action, _ in verdicts if action != "ignore"]
    reasons = [reason for _, reason in verdicts]
    if "replan" in actions:
        if len(actions) > 1:
            reasons.append("One replan covers all of these events.")
        return Decision(action="replan", reason=" ".join(reasons))
    return Decision(action="insert" if actions else "ignore", reason=" ".join(reasons))


def react(
    snapshot: ErpSnapshot,
    previous_plan: PlanAnswer,
    events: Sequence[Event],
    policy: PolicyInput = "default",
    *,
    overrides: Sequence[Override] = (),
    k_table: BaseModel | None = None,
    seed: int = 0,
    buffer_ratios: Mapping[str, float] | None = None,
) -> ReactAnswer:
    """Carry out `decide()` on a snapshot that already holds the new facts.

    `overrides` go to the engine unchanged, and only when the events call for a new plan.
    `buffer_ratios` maps an order to its own buffer ratio. The release gate never holds the
    order of a rush event.
    """
    chosen = resolve(policy)
    decision = decide(events, chosen)
    if decision.action == "ignore":
        reason = decision.reason
        if overrides:
            reason += " No new plan was made, so the overrides were not applied."
        return ReactAnswer(
            outcome="unchanged", decision=decision, reason=reason, plan=previous_plan
        )
    drum = chosen.constraints.drum_center
    if drum is not None:
        note = (
            f" {drum} was not planned first, because replans and rush inserts skip the drum step."
        )
        decision = decision.model_copy(update={"reason": decision.reason + note})
    missing = _missing_rushes(snapshot, events)
    if missing:
        plan = refused(
            missing,
            source_for(
                snapshot, chosen, "reschedule", {"missing": [issue.record for issue in missing]}
            ),
        )
    else:
        plan = run_job(
            snapshot,
            chosen,
            "reschedule",
            previous=previous_plan,
            pipelines=(RUSH_INSERT,) if decision.action == "insert" else None,
            overrides=overrides,
            k_table=k_table,
            seed=seed,
            buffer_ratios=buffer_ratios,
            rushes=[event.order for event in events if isinstance(event, Rush)],
        )
    if plan.evidence is None:
        reason = f"{decision.reason} No plan passed the checks, so the released plan stands."
        return ReactAnswer(outcome="refused", decision=decision, reason=reason, plan=plan)
    return _within_limits(snapshot, previous_plan, plan, decision, chosen)


def _within_limits(
    snapshot: ErpSnapshot,
    previous: PlanAnswer,
    plan: PlanAnswer,
    decision: Decision,
    policy: SchedulingPolicy,
) -> ReactAnswer:
    """The new plan, held to `max_churn_percent`."""
    settings = policy.reschedule
    evidence = plan.evidence
    if evidence is None:
        raise ValueError("a planned answer always carries its evidence")
    moved = churn_percent(
        evidence.compiled,
        engine_previous_plan(previous, PlantClock.of(snapshot)),
        evidence.schedule,
        move_tolerance(policy),
    )
    outcome: Outcome = "new_plan"
    reason = decision.reason
    chosen = plan
    limit = settings.max_churn_percent
    if limit is not None and moved > limit:
        keep = settings.over_limit == "keep_previous"
        outcome, chosen = ("kept_previous", previous) if keep else ("needs_approval", plan)
        reason += (
            f" The new plan moves {number_text(moved)} percent of the open steps, over "
            f"reschedule.max_churn_percent = {limit:g}, "
            f"and reschedule.over_limit = {settings.over_limit}."
        )
    return ReactAnswer(
        outcome=outcome,
        decision=decision,
        reason=reason,
        churn_percent=number_text(moved),
        released_from_frozen=plan.released_from_frozen,
        plan=chosen,
    )


def _missing_rushes(snapshot: ErpSnapshot, events: Sequence[Event]) -> list[Issue]:
    known = {order.id for order in snapshot.production_orders}
    message = "the rush order is not in the snapshot; the snapshot must hold the new facts"
    return [
        Issue(
            code="rush_order_not_in_snapshot", severity="hard", message=message, record=event.order
        )
        for event in events
        if isinstance(event, Rush) and event.order not in known
    ]


def _verdict(event: Event, settings: RescheduleSettings) -> tuple[Action, str]:
    """What one event asks for by itself, as an action and a sentence."""
    fact, switch, limit = _reading(event)
    action: Action = getattr(settings, switch)
    chosen = f"reschedule.{switch} = {action}"
    if limit is None or action == "ignore":
        return action, f"{fact}, and {chosen}."
    amount, name = limit
    setting = f"reschedule.{name} = {getattr(settings, name):g}"
    if amount < getattr(settings, name):
        return "ignore", f"{fact}, under {setting}, so it is ignored."
    return action, f"{fact}, which reaches {setting}, and {chosen}."


def _reading(event: Event) -> tuple[str, str, tuple[float, str] | None]:
    """The event in words, its on/off setting, and its amount with the limit it is held to."""
    if isinstance(event, MachineDown):
        fact = f"{event.machine} is down {event.minutes:g} minutes"
        return fact, "on_machine_down", (event.minutes, "min_down_minutes")
    if isinstance(event, Scrap):
        fact = f"{event.order} scrapped {event.percent:g} percent"
        return fact, "on_scrap", (event.percent, "min_scrap_percent")
    if isinstance(event, LateOutside):
        fact = f"{event.order} comes back from outside {event.hours:g} hours late"
        return fact, "on_late_outside", (event.hours, "min_outside_late_hours")
    if isinstance(event, Periodic):
        fact = f"The last plan is {event.hours_since_last_plan:g} hours old"
        return fact, "on_periodic", (event.hours_since_last_plan, "every_hours")
    return f"{event.order} is a rush order", "on_rush", None
