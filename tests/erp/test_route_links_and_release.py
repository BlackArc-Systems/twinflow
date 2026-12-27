"""Snapshot fields and builder options for the sequence and plan work (T-551).

Fields on a routing or order step: `wait_seconds` and `predecessors`. Options of `ErpPolicy`:
`use_queue_time`, `keep_past_release`, `look_back_days`, `whole_seconds` and `id_order`. Each
default keeps today's problem and every stored digest. Pins as in `test_new_field_digests.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from _factories import (
    calendar,
    full_snapshot,
    item,
    lineage,
    machine,
    order_operation,
    production_order,
    routing,
    snapshot,
    vendor,
    work_center,
)
from pydantic import ValidationError

from twinflow.erp.build import BuildResult, RushOrder, build_problem_from_erp, build_rush_job
from twinflow.erp.digest import snapshot_digest
from twinflow.erp.profile import load_planning_profile, profile_digest
from twinflow.erp.schema import ErpSnapshot, RoutingOperation
from twinflow.scheduling.model import Job, Operation

DEFAULT_PROFILE = "3c911f32677337b7160255a70f60313522bf9710b91e6b13c5a7b5d6d5ab04d6"
FULL_SNAPSHOT = "5f727956f040942f7d05aede36c0cdf1491e2f5582c5fc480241092edea071e2"
DAY = 86_400.0
Data = dict[str, Any]


def _step(op_id: str, **fields: Any) -> Data:
    row = order_operation(op_id, int(op_id))
    return {**row, "lineage": lineage("OrderOp", "po1", op_id), **fields}


def _outside(op_id: str, days: float, **fields: Any) -> Data:
    vendor_work = {"vendor_id": "v1", "lead_seconds": days * DAY}
    return _step(op_id, options=[], outside=vendor_work, **fields)


def _shop(*steps: Data, calendars: bool = False, **order: Any) -> ErpSnapshot:
    """One order with `steps` on one machine, as of Monday 2026-10-05 05:00 in Chicago."""
    data = snapshot()
    data.update(
        items=[item()],
        vendors=[vendor()],
        work_centers=[work_center()],
        machines=[{**machine(), "calendar_id": "cal1" if calendars else None}],
        calendars=[calendar()] if calendars else [],
        production_orders=[{**production_order(), "operations": list(steps), **order}],
    )
    return ErpSnapshot.model_validate(data)


def _build(shop: ErpSnapshot, erp: str = "") -> BuildResult:
    return build_problem_from_erp(shop, load_planning_profile(f"[erp]\n{erp}\n"))


def _job(shop: ErpSnapshot, erp: str = "") -> Job:
    result = _build(shop, erp)
    assert result.request is not None, result.issues
    (job,) = result.request.problem.jobs
    return job


def _links(job: Job) -> dict[str, dict[str, float]]:
    """`step -> {predecessor: lag}`."""

    def name(operation_id: str) -> str:
        return operation_id.removeprefix("po1:")

    return {
        name(op.id): {name(link.operation_id): link.min_lag for link in op.predecessors}
        for op in job.operations
    }


def _hard(result: BuildResult) -> list[tuple[str, tuple[str, ...]]]:
    return [
        (i.code, i.lineage.key if i.lineage else ()) for i in result.issues if i.severity == "hard"
    ]


# --- wait time and queue time ---------------------------------------------------------------


def test_the_lag_is_wait_move_and_queue_time() -> None:
    steps = (_step("10", wait_seconds=30.0, move_seconds=15.0), _step("20", queue_seconds=60.0))
    assert _links(_job(_shop(*steps)))["20"] == {"10": 105.0}
    assert _links(_job(_shop(*steps), "use_queue_time = false"))["20"] == {"10": 45.0}


def test_the_wait_before_a_vendor_step_counts_once() -> None:
    steps = (
        _step("10", wait_seconds=30.0, move_seconds=15.0),
        _outside("20", 1),
        _step("30", queue_seconds=60.0),
    )
    assert _links(_job(_shop(*steps)))["30"] == {"10": DAY + 105.0}
    assert _links(_job(_shop(*steps), "use_queue_time = false"))["30"] == {"10": DAY + 45.0}


def test_the_first_step_is_ready_now_without_its_queue_time() -> None:
    shop = _shop(_step("10", queue_seconds=60.0))
    ready = [_job(shop, erp).operations[0].ready_time for erp in ("", "use_queue_time = false")]
    assert ready == [60.0, 0.0]


def _refused(**fields: Any) -> list[tuple[Any, str]]:
    """`(field, error type)` for a routing step with `fields`."""
    with pytest.raises(ValidationError) as caught:
        RoutingOperation.model_validate({**routing()["operations"][0], **fields})
    return [(error["loc"][0], error["type"]) for error in caught.value.errors()]


def test_wait_time_is_not_negative() -> None:
    assert _refused(wait_seconds=-1.0) == [("wait_seconds", "greater_than_equal")]


# --- predecessors ---------------------------------------------------------------------------


def test_without_named_predecessors_a_step_follows_the_one_before_it() -> None:
    job = _job(_shop(_step("10"), _step("20", predecessors=None), _step("30")))
    assert _links(job) == {"10": {}, "20": {"10": 0.0}, "30": {"20": 0.0}}


def test_named_predecessors_replace_the_step_before() -> None:
    steps = (
        _step("10", move_seconds=15.0),
        _step("20", predecessors=[], move_seconds=5.0),
        _step("30", predecessors=["10", "20"], queue_seconds=60.0),
    )
    # Each link has the move time of its own predecessor.
    assert _links(_job(_shop(*steps))) == {"10": {}, "20": {}, "30": {"10": 75.0, "20": 65.0}}


def test_a_step_may_name_a_later_number() -> None:
    steps = (_step("10", predecessors=["20"]), _step("20", predecessors=[]))
    assert _links(_job(_shop(*steps))) == {"10": {"20": 0.0}, "20": {}}


def test_a_finished_predecessor_no_longer_holds_a_step() -> None:
    done = {"status": "complete", "qty_remaining": 0.0, "qty_complete": 5.0}
    steps = (
        _step("10", **done),
        _step("20", predecessors=[]),
        _step("30", predecessors=["10", "20"]),
    )
    assert _links(_job(_shop(*steps))) == {"20": {}, "30": {"20": 0.0}}


def test_two_branches_meet_after_a_vendor_step() -> None:
    steps = (
        _step("10"),
        _step("20", predecessors=[]),
        _outside("30", 2, predecessors=["10", "20"]),
        _step("40"),
    )
    lead = 2 * DAY
    assert _links(_job(_shop(*steps)))["40"] == {"10": lead, "20": lead}


def test_a_vendor_branch_delays_only_the_steps_after_it() -> None:
    # 20 is at the vendor for 2 days from now. 10 may start now; 30 waits for both.
    steps = (
        _step("10"),
        _outside("20", 2, predecessors=[]),
        _step("30", predecessors=["10", "20"]),
    )
    job = _job(_shop(*steps))
    by_id: dict[str, Operation] = {op.id: op for op in job.operations}
    assert max(job.release, by_id["po1:10"].ready_time) == 0.0
    assert max(job.release, by_id["po1:30"].ready_time) == 2 * DAY
    assert _links(job)["30"] == {"10": 0.0}


def test_the_longest_vendor_branch_at_the_end_comes_off_the_due_date() -> None:
    # Vendor steps 20 (1 day) and 30 (2 days) run side by side after step 10.
    steps = (_step("10"), _outside("20", 1), _outside("30", 2, predecessors=["10"]))
    plain = _job(_shop(_step("10"), due_date="2026-10-20")).due
    due = _job(_shop(*steps, due_date="2026-10-20")).due
    assert plain is not None and due == plain - 2 * DAY


def test_an_unknown_predecessor_blocks_the_build() -> None:
    result = _build(_shop(_step("10"), _step("20", predecessors=["99"])))
    assert _hard(result) == [("unknown_predecessor", ("po1", "20"))]


@pytest.mark.parametrize(
    "steps",
    [
        [_step("10", predecessors=["10"])],
        [_step("10", predecessors=["20"]), _step("20")],
        [_step("10", predecessors=["30"]), _step("20"), _step("30")],
    ],
)
def test_a_cycle_blocks_the_build_with_one_issue_for_the_order(steps: list[Data]) -> None:
    assert _hard(_build(_shop(*steps, lineage=lineage("ProdOrder", "po1")))) == [
        ("predecessor_cycle", ("po1",))
    ]


def test_the_list_of_predecessors_is_unique_and_bounded() -> None:
    assert _refused(predecessors=["10", "10"]) == [("predecessors", "value_error")]
    too_many = [str(n) for n in range(51)]
    assert _refused(predecessors=too_many) == [("predecessors", "too_long")]


def test_a_rush_order_follows_the_same_route_rules() -> None:
    first = {**routing()["operations"][0], "wait_seconds": 30.0}
    steps = [
        first,
        {**first, "op_id": "20", "sequence": 20, "predecessors": []},
        {**first, "op_id": "30", "sequence": 30, "predecessors": ["10", "20"]},
    ]
    shop = _shop(_step("10")).model_dump(mode="json")
    shop["routings"] = [{**routing(), "operations": steps}]
    rush = RushOrder.model_validate(
        {"order_id": "po1", "item_id": "i1", "quantity": 1, "due": "2026-10-20T00:00:00Z"}
    )
    job = build_rush_job(ErpSnapshot.model_validate(shop), load_planning_profile(""), rush)
    assert isinstance(job, Job)
    assert _links(job) == {"10": {}, "20": {}, "30": {"10": 30.0, "20": 30.0}}


# --- release dates --------------------------------------------------------------------------


def test_a_past_release_date_is_kept_only_when_asked() -> None:
    # Friday 2026-10-02 00:00 to Monday 05:00 is 3 days and 5 h: 277,200 s.
    shop = _shop(_step("10"), release_date="2026-10-02")
    today, kept = _job(shop), _job(shop, "keep_past_release = true")
    assert (today.release, today.released_at) == (0.0, None)
    assert (kept.release, kept.released_at) == (0.0, -277_200.0)


def test_a_kept_release_date_in_the_future_is_also_the_earliest_start() -> None:
    # Tuesday 00:00 is 19 h after Monday 05:00.
    kept = _job(_shop(_step("10"), release_date="2026-10-06"), "keep_past_release = true")
    assert (kept.release, kept.released_at) == (68_400.0, 68_400.0)


def test_kept_release_dates_need_a_date() -> None:
    shop = _shop(_step("10"), lineage=lineage("ProdOrder", "po1"))
    assert _hard(_build(shop, "keep_past_release = true")) == [("no_release_date", ("po1",))]
    assert _hard(_build(shop)) == []


# --- the past calendar ----------------------------------------------------------------------


def test_the_calendar_reaches_back_only_when_asked() -> None:
    # Open Mondays 06:00 to 14:00. From Monday 05:00: this Monday is 1 h to 9 h ahead. The
    # Monday before it opened 167 h ago (-601,200 s) and closed 159 h ago (-572,400 s).
    def intervals(erp: str) -> tuple[tuple[float, float], ...]:
        request = _build(_shop(_step("10"), calendars=True), erp).request
        assert request is not None
        return request.problem.calendars[0].intervals

    today = intervals("")
    assert today[0] == (3_600.0, 32_400.0)
    assert intervals("look_back_days = 7") == ((-601_200.0, -572_400.0), *today)


# --- whole seconds --------------------------------------------------------------------------

WHOLE = "whole_seconds = true"


def _work(shop: ErpSnapshot, erp: str) -> list[float]:
    """Setup plus run of each step on its one machine, in seconds."""
    return [
        op.options[0].fixed_seconds + op.options[0].unit_seconds * op.quantity
        for op in _job(shop, erp).operations
    ]


def _timed(op_id: str, setup: float, run: float, quantity: float, **fields: Any) -> Data:
    choice = {
        **order_operation()["options"][0], "setup_seconds": setup, "run_seconds_per_unit": run
    }  # fmt: skip
    amounts = {"qty_to_produce": quantity, "qty_remaining": quantity}
    return _step(op_id, options=[choice], **amounts, **fields)


def test_setup_and_run_round_up_together() -> None:
    # 0.3 s + 0.3 s = 0.6 s: one second, not one for each.
    shop = _shop(_timed("10", 0.3, 0.1, 3.0))
    assert _work(shop, "") == [pytest.approx(0.6)]
    assert _work(shop, WHOLE) == [1.0]


def test_a_whole_number_with_float_dust_does_not_become_a_second_longer() -> None:
    # 0.07 s x 100 is 7 s, but 7.000000000000001 in floats.
    assert _work(_shop(_timed("10", 0.0, 0.07, 100.0), quantity=100.0), WHOLE) == [7.0]


def test_each_wait_between_steps_rounds_up_on_its_own() -> None:
    # Wait 0.4 -> 1, move 60.6 -> 61, queue 30.6 -> 31, vendor 10.2 -> 11: 104 s, not 102.
    steps = (
        _step("10", wait_seconds=0.4, move_seconds=60.6),
        _outside("20", 10.2 / DAY),
        _step("30", queue_seconds=30.6),
    )
    assert _links(_job(_shop(*steps), WHOLE))["30"] == {"10": 104.0}


def test_the_work_left_of_a_running_step_rounds_up() -> None:
    # 3 pieces left x 0.35 s = 1.05 s.
    running = {"status": "in_process", "current_machine_id": "m1"}
    (op,) = _job(_shop(_timed("10", 0.0, 0.35, 3.0, **running)), WHOLE).operations
    assert op.status is not None and op.status.remaining_seconds == 2.0


# --- digests --------------------------------------------------------------------------------


def test_the_defaults_out_loud_keep_the_profile_digest() -> None:
    text = (
        "[erp]\nuse_queue_time = true\nkeep_past_release = false\nlook_back_days = 0\n"
        "whole_seconds = false\n"
        'id_order = "text"\n'
    )
    assert profile_digest(load_planning_profile(text)) == DEFAULT_PROFILE


@pytest.mark.parametrize(
    "line",
    [
        "use_queue_time = false",
        "keep_past_release = true",
        "look_back_days = 1",
        "whole_seconds = true",
    ]
    + ['id_order = "number"'],
)
def test_a_changed_option_changes_the_profile_digest(line: str) -> None:
    assert profile_digest(load_planning_profile(f"[erp]\n{line}\n")) != DEFAULT_PROFILE


def _full(**fields: Any) -> str:
    data = full_snapshot()
    data["production_orders"][0]["operations"][1].update(fields)
    return snapshot_digest(ErpSnapshot.model_validate(data))


def test_default_step_fields_keep_the_snapshot_digest() -> None:
    assert _full(wait_seconds=0.0, predecessors=None) == FULL_SNAPSHOT


@pytest.mark.parametrize("fields", [{"wait_seconds": 1.0}, {"predecessors": []}])
def test_a_set_step_field_changes_the_snapshot_digest(fields: Data) -> None:
    # No predecessor is not the same as "the step before".
    assert _full(**fields) != FULL_SNAPSHOT
