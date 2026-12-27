"""Input and output models of the schedule service, version 1.0.

Rows mirror ERP records and are identified by their record numbers. Unknown fields are
refused and every list is bounded. Numbers are Decimals: a float is refused on the way in,
and JSON output writes each number as a string. Times are plant local, without a timezone.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NaiveDatetime,
    ValidationError,
)

MAX_WORK_CENTERS = 300
MAX_ROUTING_STEPS = 20_000
MAX_WORK_ORDERS = 5_000
MAX_CAPACITY_EXCEPTIONS = 20_000
MAX_PREDECESSORS = 50
MAX_OPERATIONS = 10_000
"""Open steps over all planned work orders; checked after routings are joined to orders."""


def _refuse_float(value: object) -> object:
    if isinstance(value, float | bool):
        raise ValueError("send numbers as decimal strings, not float or bool")
    return value


Number = Annotated[
    Decimal, BeforeValidator(_refuse_float), Field(ge=0, max_digits=15, decimal_places=6)
]
Count = Annotated[Decimal, BeforeValidator(_refuse_float), Field(ge=0, le=1000, multiple_of=1)]
Id = Annotated[str, Field(min_length=1, max_length=200)]
PlantTime = Annotated[NaiveDatetime, Field(ge=datetime(1970, 1, 1), lt=datetime(2200, 1, 1))]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class _Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- input ----------------------------------------------------------------------------------


class WorkCenter(_Contract):
    """Parallel machines that share one daily working window.

    The window opens at `day_start` and lasts `hours_per_shift` times `shifts_per_day`, on
    each of `working_days`. It may run past midnight and then belongs to the day it opened.
    """

    number: Id
    hours_per_shift: Number
    shifts_per_day: Count = Decimal(1)
    machines: Count = Decimal(1)
    efficiency: Annotated[Number, Field(le=1000)] = Decimal(100)
    """Percent of standard: at 80, one standard hour takes 1.25 hours."""
    day_start: time = time(6)
    working_days: tuple[Weekday, ...] = Field(default=WEEKDAYS, max_length=7)


class RoutingStep(_Contract):
    """One step of a routing. `sequence` is the operation number, such as 10 or 20."""

    number: Id
    routing: Id
    sequence: Number
    center: Id
    setup_minutes: Number = Decimal(0)
    run_minutes_per_100: Number = Decimal(0)
    queue_minutes: Number = Decimal(0)
    move_minutes: Number = Decimal(0)
    wait_minutes: Number = Decimal(0)
    predecessors: tuple[Id, ...] | None = Field(default=None, max_length=MAX_PREDECESSORS)
    """Step numbers. None means the step before it by `sequence`; empty means none."""


class WorkOrder(_Contract):
    """An open order. `start` is the first day it may run and its release date for `fifo`."""

    number: Id
    routing: Id
    open_quantity: Annotated[Number, Field(gt=0)]
    due: date | None = None
    """The work must finish by the end of this day. Required; None is reported by number."""
    start: date | None = None
    completed_steps: tuple[Id, ...] = Field(default=(), max_length=MAX_ROUTING_STEPS)


class CapacityException(_Contract):
    """Working hours of each machine at one center on one date; 0 means closed."""

    number: Id
    center: Id
    date: date
    hours: Annotated[Number, Field(le=24)]


class ShopRows(_Contract):
    """What both operations read."""

    schema_version: Literal["1.0"] = "1.0"
    as_of: PlantTime
    rule: Id
    work_centers: tuple[WorkCenter, ...] = Field(max_length=MAX_WORK_CENTERS)
    routing_steps: tuple[RoutingStep, ...] = Field(max_length=MAX_ROUTING_STEPS)
    work_orders: tuple[WorkOrder, ...] = Field(max_length=MAX_WORK_ORDERS)
    capacity_exceptions: tuple[CapacityException, ...] = Field(
        default=(), max_length=MAX_CAPACITY_EXCEPTIONS
    )


class SequenceRequest(ShopRows):
    """Order the work waiting at `center`, as it stands at `as_of`."""

    center: Id


class PlanRequest(ShopRows):
    """Place every open step on a machine, starting no earlier than `start`."""

    direction: Literal["forward", "backward"]
    start: PlantTime | None = None
    """Start of the plan; None means `as_of`."""
    only_work_orders: tuple[Id, ...] | None = Field(
        default=None, min_length=1, max_length=MAX_WORK_ORDERS
    )
    """Plan only these. The others take no capacity. None means all."""
    include_queue_time: bool = False
    """Add each step's standard `queue_minutes` before it. Off by default because a finite
    plan already makes jobs wait for a machine; adding both counts the wait twice."""


# --- output ---------------------------------------------------------------------------------


class Source(_Contract):
    """Where an answer came from. The same request always has the same `run_id`."""

    engine: str
    version: str
    method: str
    run_id: str
    as_of: datetime


class SequencedStep(_Contract):
    work_order: str
    step: str
    due: date
    hours: Decimal
    """Setup plus run time at this center after efficiency, to 4 places."""
    critical_ratio: Decimal | None
    """Set for rule `critical_ratio` only, and None there when no work is left."""


class NotReady(_Contract):
    """An open step at the center that cannot start yet, so it is not in the list."""

    work_order: str
    step: str
    reason: str


class SequenceAnswer(_Contract):
    rows: tuple[SequencedStep, ...]
    not_ready: tuple[NotReady, ...]
    source: Source


class PlannedStep(_Contract):
    work_order: str
    step: str
    center: str
    sequence: Decimal
    """Position at the center, from 1, by planned start."""
    planned_start: datetime
    planned_finish: datetime


class MovedForward(_Contract):
    """A work order that backward planning could not fit, so it was planned forward."""

    work_order: str
    needed_start: datetime | None
    """When it had to start to meet its due date; None when that is years before the plan."""


class PlanAnswer(_Contract):
    rows: tuple[PlannedStep, ...]
    late: tuple[str, ...]
    """Work orders that finish after the end of their due day."""
    moved_forward: tuple[MovedForward, ...]
    source: Source


# --- errors ---------------------------------------------------------------------------------

_SHOWN_PROBLEMS = 20


@dataclass(frozen=True, slots=True)
class InputProblem:
    """One problem: the record number (or the request field) and what is wrong with it."""

    record: str
    message: str

    def __str__(self) -> str:
        return f"{self.record}: {self.message}"


class ScheduleInputError(ValueError):
    """The input cannot be scheduled. `problems` holds every problem found, not just one."""

    def __init__(self, problems: Sequence[InputProblem]) -> None:
        self.problems = tuple(problems)
        shown = [str(problem) for problem in self.problems[:_SHOWN_PROBLEMS]]
        hidden = len(self.problems) - len(shown)
        super().__init__("; ".join(shown + ([f"and {hidden} more"] if hidden else [])))


RequestT = TypeVar("RequestT", bound=ShopRows)


def parse(model: type[RequestT], request: RequestT | Mapping[str, Any]) -> RequestT:
    """The typed request; field errors become `ScheduleInputError` naming the record."""
    if isinstance(request, model):
        return request
    try:
        return model.model_validate(request)
    except ValidationError as error:
        problems = [_field_problem(request, e["loc"], e["msg"]) for e in error.errors()]
        raise ScheduleInputError(problems) from error


def _field_problem(raw: Any, loc: tuple[int | str, ...], message: str) -> InputProblem:
    """`("work_orders", 3, "due")` becomes the number of that row and `due: message`."""
    if len(loc) < 2:
        return InputProblem(str(loc[0]) if loc else "request", message)
    table, position, *field = loc
    try:
        record = str(raw[table][position]["number"])
    except (KeyError, IndexError, TypeError):
        record = f"{table}[{position}]"
    path = ".".join(str(part) for part in field)
    return InputProblem(record, f"{path}: {message}" if path else message)
