"""The two operations: parse the request, run the named algorithm, write the answer."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

import twinflow
from twinflow.schedule_service.algorithms import get_algorithm
from twinflow.schedule_service.contract import (
    InputProblem,
    MovedForward,
    NotReady,
    PlanAnswer,
    PlannedStep,
    PlanRequest,
    ScheduleInputError,
    SequenceAnswer,
    SequencedStep,
    SequenceRequest,
    ShopRows,
    Source,
    parse,
)
from twinflow.schedule_service.shop import Operation, Shop, build_shop, natural_key


def sequence(request: SequenceRequest | Mapping[str, Any]) -> SequenceAnswer:
    """The work waiting at one center, in the order the rule says to run it.

    A step waits at the center when its work order has started and every earlier step is
    complete. Other open steps at the center are listed in `not_ready` with the reason.
    """
    rows = parse(SequenceRequest, request)
    algorithm = get_algorithm(rows.rule)
    if rows.center not in {center.number for center in rows.work_centers}:
        raise ScheduleInputError([InputProblem(rows.center, "work center is not in work_centers")])
    shop = build_shop(rows, rows.as_of, need_start=algorithm.needs_start)
    waiting, not_ready = [], []
    for operation in sorted(shop.operations, key=lambda o: o.rank):
        if operation.center != rows.center:
            continue
        reason = _blocked_by(operation, shop)
        if reason is None:
            waiting.append(operation)
        else:
            blocked = NotReady(work_order=operation.work_order, step=operation.step, reason=reason)
            not_ready.append(blocked)
    with_ratio = rows.rule == "critical_ratio"
    return SequenceAnswer(
        rows=tuple(
            SequencedStep(
                work_order=o.work_order,
                step=o.step,
                due=shop.due_date(o),
                hours=_quotient(o.seconds, 3600),
                critical_ratio=_quotient(o.due, o.work_left)
                if with_ratio and o.work_left
                else None,
            )
            for o in algorithm.order_queue(waiting, 0)
        ),
        not_ready=tuple(not_ready),
        source=_source(rows, f"sequence/{rows.rule}"),
    )


def plan(request: PlanRequest | Mapping[str, Any]) -> PlanAnswer:
    """Start and finish times for every open step, within finite capacity.

    Backward plans finish each work order as late as its due date allows. One that would have
    to start before the plan does is planned forward instead and listed in `moved_forward`.
    """
    rows = parse(PlanRequest, request)
    algorithm = get_algorithm(rows.rule)
    start = rows.start or rows.as_of
    if start < rows.as_of:
        raise ScheduleInputError([InputProblem("start", "plan start is before as_of")])
    shop = build_shop(
        rows,
        start,
        only=rows.only_work_orders,
        include_queue=rows.include_queue_time,
        need_start=algorithm.needs_start,
    )
    placement = algorithm.plan(shop, rows.direction)
    placed = sorted(
        zip(shop.operations, placement.spans, strict=True),
        key=lambda pair: (
            natural_key(pair[0].center),
            pair[1].start,
            pair[1].finish,
            pair[0].rank,
        ),
    )
    positions: dict[str, int] = {}
    planned = []
    late = set()
    for operation, span in placed:
        positions[operation.center] = positions.get(operation.center, 0) + 1
        planned.append(
            PlannedStep(
                work_order=operation.work_order,
                step=operation.step,
                center=operation.center,
                sequence=Decimal(positions[operation.center]),
                planned_start=shop.moment(span.start),
                planned_finish=shop.moment(span.finish),
            )
        )
        if span.finish > operation.due:
            late.add(operation.work_order)
    return PlanAnswer(
        rows=tuple(planned),
        late=tuple(sorted(late, key=natural_key)),
        moved_forward=tuple(
            MovedForward(
                work_order=order,
                needed_start=None if needed is None else shop.moment(needed),
            )
            for order, needed in sorted(
                placement.moved.items(), key=lambda item: natural_key(item[0])
            )
        ),
        source=_source(rows, f"plan/{rows.direction}/{rows.rule}"),
    )


def _blocked_by(operation: Operation, shop: Shop) -> str | None:
    if operation.after:
        steps = ", ".join(shop.operations[index].step for index, _ in operation.after)
        return f"waits for step {steps}"
    if operation.released > 0:
        return f"work order starts {shop.moment(operation.released).date()}"
    return None


def _quotient(numerator: int, denominator: int) -> Decimal:
    """To 4 places, half to even, whatever Decimal context the caller has set."""
    with localcontext(prec=50, rounding=ROUND_HALF_EVEN):
        return (Decimal(numerator) / Decimal(denominator)).quantize(Decimal("0.0001"))


def _source(rows: ShopRows, method: str) -> Source:
    """The run id is a hash of the engine version, the method and the whole request."""
    text = f"{twinflow.__version__}\n{method}\n{rows.model_dump_json()}"
    digest = hashlib.sha256(text.encode()).hexdigest()
    return Source(
        engine="twinflow",
        version=twinflow.__version__,
        method=method,
        run_id=f"sch-{digest[:16]}",
        as_of=rows.as_of,
    )
