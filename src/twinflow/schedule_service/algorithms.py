"""Scheduling algorithms by name.

A request names its algorithm in `rule`. An `Algorithm` says how to order a queue and how to
plan a shop, so a later one (a new priority rule or a whole new planner) is one more entry
in `ALGORITHMS` and changes neither the request nor the answer.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from twinflow.schedule_service.contract import InputProblem, ScheduleInputError
from twinflow.schedule_service.dispatch import (
    Placement,
    Priority,
    Rule,
    plan_backward,
    plan_forward,
)
from twinflow.schedule_service.shop import Operation, Shop

Direction = Literal["forward", "backward"]

# Ratios are compared as integers scaled by 2**80. Two different ratios of numbers below
# 2**40 seconds differ by more than 2**-80, so the order is exact and faster than Fraction.
_RATIO_BITS = 80


@dataclass(frozen=True, slots=True)
class Algorithm:
    """`order_queue(waiting, now)` for `sequence`; `plan(shop, direction)` for `plan`."""

    name: str
    order_queue: Callable[[Iterable[Operation], int], list[Operation]]
    plan: Callable[[Shop, Direction], Placement]
    needs_start: bool = False
    """True when every work order must have a start date."""


def priority_rule(
    name: str, rule: Rule | Callable[[Operation, int], int], *, needs_start: bool = False
) -> Algorithm:
    """An algorithm that always runs the waiting operation with the smallest `rule` value.

    Ties go to the lower work order number, then the earlier step.
    """

    def priority(operation: Operation, now: int) -> Priority:
        value = rule(operation, now)
        return value if isinstance(value, tuple) else (value,)

    def order_queue(waiting: Iterable[Operation], now: int) -> list[Operation]:
        return sorted(waiting, key=lambda o: (priority(o, now), o.rank))

    def plan(shop: Shop, direction: Direction) -> Placement:
        planner = plan_forward if direction == "forward" else plan_backward
        return planner(shop, priority)

    return Algorithm(name, order_queue, plan, needs_start)


def _earliest_due(operation: Operation, now: int) -> int:
    return operation.due


def _shortest_time(operation: Operation, now: int) -> int:
    return operation.seconds


def _oldest_released(operation: Operation, now: int) -> int:
    return operation.released


def _critical_ratio(operation: Operation, now: int) -> Priority:
    """(time left to due) / (work left); negative once overdue; last when no work is left."""
    if operation.work_left == 0:
        return (1, 0)
    return (0, ((operation.due - now) << _RATIO_BITS) // operation.work_left)


_BUILT_IN: Sequence[Algorithm] = (
    priority_rule("edd", _earliest_due),
    priority_rule("spt", _shortest_time),
    priority_rule("critical_ratio", _critical_ratio),
    priority_rule("fifo", _oldest_released, needs_start=True),
)

ALGORITHMS: dict[str, Algorithm] = {algorithm.name: algorithm for algorithm in _BUILT_IN}


def get_algorithm(name: str) -> Algorithm:
    if name not in ALGORITHMS:
        known = ", ".join(sorted(ALGORITHMS))
        raise ScheduleInputError([InputProblem("rule", f"unknown rule {name!r}; known: {known}")])
    return ALGORITHMS[name]
