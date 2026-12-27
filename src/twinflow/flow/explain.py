"""Turn the engine's facts about a plan into short sentences with record numbers.

Nothing here judges or recomputes a plan. The engine says what each step waited for; this
module names the policy and the setting behind it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from twinflow.flow.answers import (
    PLACES,
    SECONDS_PER_HOUR,
    Evidence,
    Issue,
    PlanAnswer,
    Source,
    StepRef,
    hours_text,
    number_text,
    operation_id,
    quotient_text,
)
from twinflow.flow.plan import PolicyInput
from twinflow.flow.policy import (
    RUSH_INSERT,
    SchedulingPolicy,
    policy_ref,
    resolve,
    stages,
)
from twinflow.scheduling import (
    JobLink,
    LateCause,
    LateCauseName,
    OperationFacts,
    Wait,
    is_registered_solver,
    late_causes,
    late_facts,
    order_facts,
    solver_accepts_tie_break,
)

Names = dict[str, tuple[str, str]]
SECONDS_PER_DAY = 86_400


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChainLink(_Record):
    """Hours one record kept an order waiting. `record` is None when none is to blame."""

    cause: LateCauseName
    record: str | None
    hours: str
    text: str


class Explanation(_Record):
    """Sentences about a plan, or the named reason there are none.

    `explain_late` also fills `chain`, from the last step back, and `days_late`, which stays
    None for an order without a due date.
    """

    status: Literal["explained", "refused"]
    sentences: tuple[str, ...] = ()
    days_late: str | None = None
    chain: tuple[ChainLink, ...] = ()
    issues: tuple[Issue, ...] = ()
    source: Source


def explain_late(answer: PlanAnswer, order: str, policy: PolicyInput) -> Explanation:
    """Why `order` finishes when it does, back from its last step."""
    chosen = resolve(policy)
    evidence = _usable_evidence(answer, chosen)
    if isinstance(evidence, Issue):
        return _refused(answer, evidence)
    if order not in {row.order for row in answer.rows}:
        return _refused(answer, _issue("order_not_in_plan", "the plan has no such order", order))
    facts = late_facts(evidence.compiled, evidence.schedule, order)
    clock, names = evidence.clock(), evidence.step_names()
    finish = clock.text(facts.completion)
    if facts.due is None:
        first = f"{order} has no due date and finishes {finish}."
    elif facts.seconds_late:
        late = hours_text(facts.seconds_late)
        first = f"{order} is due {clock.text(facts.due)} and finishes {finish}, {late} late."
    else:
        first = f"{order} is not late: it is due {clock.text(facts.due)} and finishes {finish}."
    waits = [
        _wait_sentence(link, wait, names, chosen) for link in facts.chain for wait in link.waits
    ]
    made = f"The plan was made by {answer.source.method}."
    days = None if facts.due is None else quotient_text(facts.seconds_late, SECONDS_PER_DAY, PLACES)
    chain = tuple(
        _chain_link(order, cause, names, chosen)
        for cause in late_causes(evidence.compiled, facts, evidence.delays)
    )
    explained = _explained(answer, [first, *waits, made])
    return explained.model_copy(update={"days_late": days, "chain": chain})


def why_this_order(
    answer: PlanAnswer, first: StepRef, second: StepRef, policy: PolicyInput
) -> Explanation:
    """Why one of two steps on the same machine runs before the other, asked in any order."""
    chosen = resolve(policy)
    evidence = _usable_evidence(answer, chosen)
    if isinstance(evidence, Issue):
        return _refused(answer, evidence)
    problem = _bad_pair(answer, first, second)
    if problem is not None:
        return _refused(answer, problem)
    facts = order_facts(
        evidence.compiled,
        evidence.schedule,
        operation_id(first.order, first.step),
        operation_id(second.order, second.step),
    )
    clock, names = evidence.clock(), evidence.step_names()
    ran_first, ran_second = _step(facts.first, names), _step(facts.second, names)
    sentences = [
        f"On {facts.machine_id}, {ran_first} starts {clock.text(facts.first.start)} and "
        f"{ran_second} starts {clock.text(facts.second.start)}."
    ]
    if not facts.second_ready_at_first_start:
        earliest = clock.text(facts.second.earliest_start)
        sentences.append(
            f"{_capital(ran_second)} could not start before {earliest}, so it could not go first."
        )
        return _explained(answer, sentences)
    sentences.append(
        f"{_capital(ran_second)} could also have started first, so the order was a choice."
    )
    for operation in (facts.first, facts.second):
        due = "no due date" if operation.due is None else f"due {clock.text(operation.due)}"
        sentences.append(
            f"{_capital(_step(operation, names))}: {due}, weight {number_text(operation.weight)}, "
            f"setup {hours_text(operation.setup_seconds)}, run {hours_text(operation.run_seconds)}."
        )
    sentences.append(_choice_sentence(answer, chosen))
    return _explained(answer, sentences)


def _usable_evidence(answer: PlanAnswer, policy: SchedulingPolicy) -> Evidence | Issue:
    if answer.source.policy != policy_ref(policy):
        made = answer.source.policy
        message = f"the plan was made under policy {made.id}, version {made.version}"
        return _issue("policy_mismatch", f"{message}, not under the policy given", policy.id)
    if answer.status != "planned":
        return _issue("no_plan", "the answer holds no plan to explain")
    if answer.evidence is None:
        return _issue(
            "evidence_missing",
            "the plan was stored without its evidence; store answer.evidence with the plan",
        )
    return answer.evidence


def _bad_pair(answer: PlanAnswer, first: StepRef, second: StepRef) -> Issue | None:
    machines = {(row.order, row.step): row.machine for row in answer.rows}
    for asked in (first, second):
        if (asked.order, asked.step) not in machines:
            record = f"{asked.order} {asked.step}"
            return _issue("step_not_in_plan", "the plan has no such step", record)
    if first == second:
        return _issue("same_step", "name two different steps")
    if machines[first.order, first.step] != machines[second.order, second.step]:
        return _issue("different_machines", "the two steps run on different machines")
    return None


def _chain_link(order: str, cause: LateCause, names: Names, policy: SchedulingPolicy) -> ChainLink:
    return ChainLink(
        cause=cause.cause,
        record=cause.record,
        hours=quotient_text(cause.seconds, SECONDS_PER_HOUR, PLACES),
        text=_cause_text(order, cause, names, policy),
    )


def _cause_text(order: str, cause: LateCause, names: Names, policy: SchedulingPolicy) -> str:
    hours = hours_text(cause.seconds)
    if cause.link is None or cause.wait is None:
        return f"{order} needs {hours} for outside work at {cause.record} after its last step."
    if cause.cause == "material":
        why = f"for material from {cause.record}"
    elif cause.cause == "release":
        why = "for its release date"
    elif cause.cause == "vendor":
        why = f"for outside work at {cause.record}"
    elif cause.cause == "queue":
        why = f"to move to and queue at {cause.record}"
    else:
        return _wait_sentence(cause.link, cause.wait, names, policy)
    return f"{_capital(_named(cause.link.operation_id, names))} waited {hours} {why}."


def _wait_sentence(link: JobLink, wait: Wait, names: Names, policy: SchedulingPolicy) -> str:
    who, machine, hours = (
        _named(link.operation_id, names),
        link.machine_id,
        hours_text(wait.seconds),
    )
    other = _named(wait.operation_id, names) if wait.operation_id else None
    if wait.cause == "predecessor":
        why = f"after {other} finished, for move, queue or outside time"
    elif wait.cause == "release":
        why = "for its release or its material"
    elif wait.cause == "machine_busy":
        why = f"for {machine}, which {f'ran {other}' if other else 'was not free yet'}"
    elif wait.cause == "calendar_closed":
        why = f"for {machine} to open"
    elif wait.cause == "operators":
        why = f"for operators{f' of {wait.pool_id}' if wait.pool_id else ''}"
    elif wait.cause == "pin":
        frozen = policy.reschedule.frozen_hours
        why = f"because it was held in place (reschedule.frozen_hours = {frozen:g})"
    else:
        why = "for a reason the engine could not name"
    return f"{_capital(who)} waited {hours} {why}."


def _choice_sentence(answer: PlanAnswer, policy: SchedulingPolicy) -> str:
    job, *route = answer.source.method.split("/")
    solver = route[-1]
    setting = "reschedule.on_rush" if solver == RUSH_INSERT else f"solvers.{job}"
    sentence = f"The choice was made by {answer.source.method}, set in {setting}."
    if len(route) > 1:
        _, _, used = route[0].partition(":")
        by = f" by {used}" if used else ""
        sentence += f" {policy.constraints.drum_center} was planned first{by} (solvers.drum)."
    if any(solver_accepts_tie_break(name) for name in stages(solver) if is_registered_solver(name)):
        sentence += f" Equal priorities go by solvers.tie_break = {policy.solvers.tie_break}."
    return sentence


def _named(op_id: str, names: Names) -> str:
    order, step = names[op_id]
    return f"step {step} of {order}"


def _step(facts: OperationFacts, names: Names) -> str:
    return _named(facts.operation_id, names)


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _issue(code: str, message: str, record: str | None = None) -> Issue:
    return Issue(code=code, severity="hard", message=message, record=record)


def _refused(answer: PlanAnswer, issue: Issue) -> Explanation:
    return Explanation(status="refused", issues=(issue,), source=answer.source)


def _explained(answer: PlanAnswer, sentences: Sequence[str]) -> Explanation:
    ref = answer.source.policy
    policy = f"Policy {ref.id}, version {ref.version}, digest {ref.digest[:12]}."
    return Explanation(status="explained", sentences=(*sentences, policy), source=answer.source)
