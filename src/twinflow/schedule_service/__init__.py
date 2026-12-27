"""Headless schedule service: plain ERP rows in, a dispatch list or a finite plan out.

Two operations, each a pure function of its input:

- `sequence(request)`: the order to run the work waiting at one work center.
- `plan(request)`: finite capacity start and finish times, forward or backward.

A request is a `SequenceRequest` or `PlanRequest`, or the same data as a plain mapping. Every
number is a Decimal string on the way in and out. Bad input raises `ScheduleInputError`, which
lists every problem by record number. Nothing here reads a clock, a file or a network.
See docs/schedule-service.md.
"""

from twinflow.schedule_service.contract import (
    MAX_OPERATIONS,
    MAX_WORK_ORDERS,
    CapacityException,
    InputProblem,
    MovedForward,
    NotReady,
    PlanAnswer,
    PlannedStep,
    PlanRequest,
    RoutingStep,
    ScheduleInputError,
    SequenceAnswer,
    SequencedStep,
    SequenceRequest,
    Source,
    WorkCenter,
    WorkOrder,
)
from twinflow.schedule_service.service import plan, sequence

__all__ = [
    "MAX_OPERATIONS",
    "MAX_WORK_ORDERS",
    "CapacityException",
    "InputProblem",
    "MovedForward",
    "NotReady",
    "PlanAnswer",
    "PlanRequest",
    "PlannedStep",
    "RoutingStep",
    "ScheduleInputError",
    "SequenceAnswer",
    "SequenceRequest",
    "SequencedStep",
    "Source",
    "WorkCenter",
    "WorkOrder",
    "plan",
    "sequence",
]
