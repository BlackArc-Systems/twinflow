"""What each job waits for before and between its steps, with the record behind it.

The problem holds only sums: a release, a ready time, a lag. `known_delays` lists their parts
as the builder knew them, for `scheduling.late_causes`. It copies facts and splits nothing:
parts may cover the same time, and the order for one step (release date, material, vendors in
route order, queue) says which one counts first.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from twinflow.erp._jobs import JobHead
from twinflow.erp._routes import RouteStep, VendorPath, vendor_lead
from twinflow.erp.materials import MaterialPlan
from twinflow.erp.profile import ErpPolicy
from twinflow.scheduling import KnownDelay

__all__ = ["known_delays"]


def known_delays(
    heads: Iterable[JobHead], materials: MaterialPlan, policy: ErpPolicy
) -> tuple[KnownDelay, ...]:
    """The delays of every job, by job and step."""
    return tuple(delay for head in heads for delay in _of_job(head, materials, policy))


def _of_job(head: JobHead, materials: MaterialPlan, policy: ErpPolicy) -> Iterator[KnownDelay]:
    for step in head.walk.steps:
        yield from _of_step(head, step, materials, policy)
    yield from _vendors(head, None, head.walk.last_vendors, 0.0, policy)


def _of_step(
    head: JobHead, step: RouteStep, materials: MaterialPlan, policy: ErpPolicy
) -> Iterator[KnownDelay]:
    order, op_id = head.order.id, step.op.op_id
    operation_id = f"{order}:{op_id}"
    # The release date and the material of the whole order hold back only its first steps.
    first = not step.links
    if first and head.release_date > 0:
        yield KnownDelay(
            job_id=order,
            operation_id=operation_id,
            cause="release",
            record=order,
            until=head.release_date,
        )
    needs = [(order, None), (order, op_id)] if first else [(order, op_id)]
    arriving = sorted(
        (materials.ready[key], materials.completed_by[key])
        for key in needs
        if key in materials.completed_by and materials.ready[key] > 0
    )
    for until, purchase_order in arriving:
        yield KnownDelay(
            job_id=order,
            operation_id=operation_id,
            cause="material",
            record=purchase_order,
            until=until,
        )
    yield from _vendors(head, operation_id, step.vendors, 0.0, policy)
    for link in step.links:
        yield from _vendors(
            head,
            operation_id,
            link.vendors,
            link.handover,
            policy,
            after_step=f"{order}:{link.op_id}",
        )
    if step.queue and step.ready:
        yield KnownDelay(
            job_id=order,
            operation_id=operation_id,
            cause="queue",
            record=step.op.work_center_id,
            after=step.ready - step.queue,
            until=step.ready,
        )


def _vendors(
    head: JobHead,
    operation_id: str | None,
    vendors: VendorPath,
    after: float,
    policy: ErpPolicy,
    after_step: str | None = None,
) -> Iterator[KnownDelay]:
    """One vendor after the other, the first one `after` seconds past `after_step` (or `as_of`)."""
    for op in vendors:
        until = after + vendor_lead((op,), policy)
        if op.outside is not None and until > after:
            yield KnownDelay(
                job_id=head.order.id,
                operation_id=operation_id,
                cause="vendor",
                record=op.outside.vendor_id,
                after=after,
                until=until,
                from_operation_id=after_step,
            )
        after = until
