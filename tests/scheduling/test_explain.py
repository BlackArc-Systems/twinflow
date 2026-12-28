"""Why a job is late and why one op ran before another, as facts (`twinflow.scheduling.explain`).

Every schedule is worked by hand and first passes the independent verifier, so each fact is
read off a plan that is really allowed. Times are seconds.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
import test_properties
from kernel_cases import compile_request, machine, op, request_from

from twinflow.scheduling.explain import JobLateness, JobLink, late_facts, late_jobs, order_facts
from twinflow.scheduling.model import Assignment, CompiledProblem, Schedule
from twinflow.scheduling.solver import solve
from twinflow.scheduling.verifier import verify

Row = tuple[str, str, float, float, float]


def _job(job_id: str, *operations: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"id": job_id, "operations": list(operations)} | fields


def _case(
    jobs: Sequence[dict[str, Any]],
    rows: Sequence[Row],
    machines: Sequence[dict[str, Any]] = (machine("M1"), machine("M2")),
    **problem: Any,
) -> tuple[CompiledProblem, Schedule]:
    """The compiled problem and the hand-made schedule, checked by the verifier."""
    data = {
        "id": "explain",
        "jobs": list(jobs),
        "machines": list(machines),
        "work_centers": [{"id": "WC"}],
    }
    request = request_from(data | problem)
    compiled = compile_request(request)
    schedule = Schedule(
        status="FEASIBLE",
        solver="by_hand",
        elapsed_seconds=0.0,
        assignments=tuple(
            Assignment(operation_id=o, machine_id=m, start=s, setup_end=p, end=e)
            for o, m, s, p, e in rows
        ),
    )
    checked = verify(compiled, request.overrides, schedule)
    assert checked.valid, checked.issues
    return compiled, schedule


def _waits(link: JobLink) -> list[tuple[str, float]]:
    return [(wait.cause, wait.seconds) for wait in link.waits]


# --- late_facts: one case per cause -------------------------------------------------------------


def test_an_op_that_starts_at_now_waited_for_nothing() -> None:
    case = _case([_job("A", op("A-1", {"M1": 10}), due=4)], [("A-1", "M1", 5, 5, 15)], now=5)
    facts = late_facts(*case, "A")
    assert (facts.due, facts.completion, facts.seconds_late) == (4, 15, 11)
    (link,) = facts.chain
    assert (link.cause, link.waits, link.waiting_from) == ("plan_start", (), 5)


def test_release_or_material_ready() -> None:
    operation = op("A-1", {"M1": 10}, ready_time=30)
    case = _case([_job("A", operation, release=20, due=35)], [("A-1", "M1", 30, 30, 40)])
    facts = late_facts(*case, "A")
    assert facts.seconds_late == 5
    assert _waits(facts.chain[0]) == [("release", 30)]
    assert facts.chain[0].cause == "release"


def test_predecessor_lag_holds_the_outside_processing_time() -> None:
    ops = (
        op("A-1", {"M1": 10}),
        op("A-2", {"M2": 5}, after=[{"operation_id": "A-1", "min_lag": 100}]),
    )
    case = _case([_job("A", *ops, due=50)], [("A-1", "M1", 0, 0, 10), ("A-2", "M2", 110, 110, 115)])
    facts = late_facts(*case, "A")
    assert facts.seconds_late == 65
    last, first = facts.chain
    assert (last.operation_id, last.cause, last.predecessor_id) == ("A-2", "predecessor", "A-1")
    (wait,) = last.waits
    assert (wait.seconds, wait.operation_id, wait.lag_seconds) == (100, "A-1", 100)
    assert (first.operation_id, first.cause, first.predecessor_id) == ("A-1", "plan_start", None)


def test_a_predecessor_without_lag_sets_the_start_and_costs_no_wait() -> None:
    ops = (op("A-1", {"M1": 10}), op("A-2", {"M2": 5}, after=["A-1"]))
    case = _case([_job("A", *ops)], [("A-1", "M1", 0, 0, 10), ("A-2", "M2", 10, 10, 15)])
    link = late_facts(*case, "A").chain[0]
    assert (link.cause, link.waits) == ("predecessor", ())


def test_machine_busy_names_the_op_that_held_it() -> None:
    case = _case(
        [_job("A", op("A-1", {"M1": 10}), due=15), _job("B", op("B-1", {"M1": 20}))],
        [("B-1", "M1", 0, 0, 20), ("A-1", "M1", 20, 20, 30)],
    )
    facts = late_facts(*case, "A")
    assert facts.seconds_late == 15
    (wait,) = facts.chain[0].waits
    assert (wait.cause, wait.seconds, wait.operation_id) == ("machine_busy", 20, "B-1")


def test_a_busy_machine_does_not_count_while_the_material_is_not_there() -> None:
    # B holds M1 until 20 and the material of A comes at 30: the machine cost A nothing.
    late_material = op("A-1", {"M1": 10}, ready_time=30)
    rows: list[Row] = [("B-1", "M1", 0, 0, 20), ("A-1", "M1", 30, 30, 40)]
    case = _case([_job("A", late_material), _job("B", op("B-1", {"M1": 20}))], rows)
    assert _waits(late_facts(*case, "A").chain[0]) == [("release", 30)]


def test_a_busy_machine_counts_from_the_moment_the_material_is_there() -> None:
    late_material = op("A-1", {"M1": 10}, ready_time=12)
    rows: list[Row] = [("B-1", "M1", 0, 0, 20), ("A-1", "M1", 20, 20, 30)]
    case = _case([_job("A", late_material), _job("B", op("B-1", {"M1": 20}))], rows)
    assert _waits(late_facts(*case, "A").chain[0]) == [("release", 12), ("machine_busy", 8)]


def test_a_busy_machine_does_not_count_while_the_job_is_at_a_vendor() -> None:
    # A-1 ends 10 and the vendor keeps it until 60; B leaves M2 at 50
    ops = (
        op("A-1", {"M1": 10}),
        op("A-2", {"M2": 10}, after=[{"operation_id": "A-1", "min_lag": 50}]),
    )
    rows: list[Row] = [
        ("A-1", "M1", 0, 0, 10),
        ("B-1", "M2", 0, 0, 50),
        ("A-2", "M2", 60, 60, 70),
    ]
    case = _case([_job("A", *ops), _job("B", op("B-1", {"M2": 50}))], rows)
    assert _waits(late_facts(*case, "A").chain[0]) == [("predecessor", 50)]


def test_machine_not_free_yet_is_machine_busy_without_an_op() -> None:
    machines = [machine("M1", state={"available_from": 12})]
    case = _case([_job("A", op("A-1", {"M1": 10}))], [("A-1", "M1", 12, 12, 22)], machines)
    (wait,) = late_facts(*case, "A").chain[0].waits
    assert (wait.cause, wait.seconds, wait.operation_id) == ("machine_busy", 12, None)


def test_calendar_closed_covers_a_shift_too_short_for_the_op() -> None:
    # [0, 8) is too short for 10 s of work, so the op waits for the shift that opens at 20
    case = _case(
        [_job("A", op("A-1", {"M1": 10}), due=10)],
        [("A-1", "M1", 20, 20, 30)],
        [machine("M1", calendar_id="C")],
        calendars=[{"id": "C", "intervals": [(0, 8), (20, 40)]}],
    )
    link = late_facts(*case, "A").chain[0]
    assert (link.cause, _waits(link)) == ("calendar_closed", [("calendar_closed", 20)])


def _crew(phase: str = "both") -> list[dict[str, Any]]:
    return [{"pool_id": "CREW", "quantity": 1, "phase": phase}]


def test_operators_busy_on_another_machine() -> None:
    case = _case(
        [
            _job("A", op("A-1", {"M1": 10}, operator_needs=_crew())),
            _job("B", op("B-1", {"M2": 15}, operator_needs=_crew())),
        ],
        [("B-1", "M2", 0, 0, 15), ("A-1", "M1", 15, 15, 25)],
        operator_pools=[{"id": "CREW", "size": 1}],
    )
    (wait,) = late_facts(*case, "A").chain[0].waits
    assert (wait.cause, wait.seconds, wait.pool_id) == ("operators", 15, "CREW")


def test_operators_off_shift_while_the_machine_calendar_is_open() -> None:
    case = _case(
        [_job("A", op("A-1", {"M1": 10}, operator_needs=_crew()))],
        [("A-1", "M1", 25, 25, 35)],
        [machine("M1", calendar_id="C")],
        calendars=[{"id": "C", "intervals": [(5, 90)]}, {"id": "P", "intervals": [(25, 60)]}],
        operator_pools=[{"id": "CREW", "size": 1, "calendar_id": "P"}],
    )
    assert _waits(late_facts(*case, "A").chain[0]) == [("calendar_closed", 5), ("operators", 20)]


def test_pin() -> None:
    operation = op("A-1", {"M1": 10}, pin={"earliest_start": 40, "latest_start": 40})
    case = _case([_job("A", operation)], [("A-1", "M1", 40, 40, 50)])
    assert _waits(late_facts(*case, "A").chain[0]) == [("pin", 40)]


def test_a_start_nothing_explains_is_unexplained() -> None:
    case = _case([_job("A", op("A-1", {"M1": 10}))], [("A-1", "M1", 7, 7, 17)])
    link = late_facts(*case, "A").chain[0]
    assert (link.cause, _waits(link)) == ("unexplained", [("unexplained", 7)])


# --- late_facts: the chain ------------------------------------------------------------------------


def test_waits_of_one_op_add_up_from_its_predecessor_to_its_start() -> None:
    # A-1 ends 10; outside 20 -> 30; B holds M2 until 50; M2 opens again at 100; 5 s unexplained
    ops = (
        op("A-1", {"M1": 10}),
        op("A-2", {"M2": 10}, after=[{"operation_id": "A-1", "min_lag": 20}]),
    )
    case = _case(
        [_job("A", *ops, due=60), _job("B", op("B-1", {"M2": 25}, ready_time=25))],
        [("A-1", "M1", 0, 0, 10), ("B-1", "M2", 25, 25, 50), ("A-2", "M2", 105, 105, 115)],
        [machine("M1"), machine("M2", calendar_id="C")],
        calendars=[{"id": "C", "intervals": [(0, 50), (100, 200)]}],
    )
    facts = late_facts(*case, "A")
    link = facts.chain[0]
    assert _waits(link) == [
        ("predecessor", 20),
        ("machine_busy", 20),
        ("calendar_closed", 50),
        ("unexplained", 5),
    ]
    assert link.waiting_from == 10
    assert link.waiting_from + sum(w.seconds for w in link.waits) == link.start


def test_the_chain_follows_the_predecessor_that_was_ready_last() -> None:
    ops = (
        op("A-1", {"M1": 10}),
        op("A-2", {"M2": 30}),
        op("A-3", {"M1": 5}, after=["A-1", "A-2"]),
    )
    rows: list[Row] = [
        ("A-1", "M1", 0, 0, 10),
        ("A-2", "M2", 0, 0, 30),
        ("A-3", "M1", 30, 30, 35),
    ]
    facts = late_facts(*_case([_job("A", *ops)], rows), "A")
    assert [link.operation_id for link in facts.chain] == ["A-3", "A-2"]


def test_detached_setup_runs_during_the_lag() -> None:
    # gate 10 + 20 = 30 at setup_end; the 8 s setup starts at 22, so only 12 s are waited
    ops = (
        op("A-1", {"M1": 10}),
        op(
            "A-2",
            {"M2": 5},
            after=[{"operation_id": "A-1", "min_lag": 20}],
            setup_detached=True,
        ),
    )
    case = _case(
        [_job("A", *ops)],
        [("A-1", "M1", 0, 0, 10), ("A-2", "M2", 22, 30, 35)],
        [machine("M1"), machine("M2", setup_function_id="S")],
        setup_functions=[{"id": "S", "terms": [], "default_seconds": 8}],
    )
    (wait,) = late_facts(*case, "A").chain[0].waits
    assert (wait.cause, wait.seconds, wait.lag_seconds) == ("predecessor", 12, 20)


def test_transfer_lot_counts_from_the_lot_not_the_predecessor_end() -> None:
    # A-1 makes 10 pieces of 2 s; the lot of 3 is ready at 6 and A-2 (1 s a piece) starts at 13:
    # its last lot needs 20 + 3 x 1 = 23 = 13 + 10
    def pieces(op_id: str, m: str, unit: float, after: Any = ()) -> dict[str, Any]:
        data = op(op_id, {m: 0}, after=after, quantity=10)
        data["options"][0]["unit_seconds"] = unit
        return data

    link = {"operation_id": "A-1", "overlap_quantity": 3}
    case = _case(
        [_job("A", pieces("A-1", "M1", 2), pieces("A-2", "M2", 1, [link]))],
        [("A-1", "M1", 0, 0, 20), ("A-2", "M2", 13, 13, 23)],
    )
    last = late_facts(*case, "A").chain[0]
    assert (last.waiting_from, _waits(last)) == (6, [("predecessor", 7)])


def test_an_in_progress_op_was_running_at_plan_start() -> None:
    status = {"state": "in_progress", "machine_id": "M1", "remaining_seconds": 6}
    ops = (op("A-1", {"M1": 10}, status=status), op("A-2", {"M2": 5}, after=["A-1"]))
    case = _case([_job("A", *ops)], [("A-1", "M1", 0, 0, 6), ("A-2", "M2", 6, 6, 11)])
    assert [link.cause for link in late_facts(*case, "A").chain] == ["predecessor", "plan_start"]


def test_on_time_and_without_due_date_are_zero_seconds_late() -> None:
    case = _case(
        [_job("A", op("A-1", {"M1": 10}), due=10), _job("B", op("B-1", {"M2": 10}))],
        [("A-1", "M1", 0, 0, 10), ("B-1", "M2", 0, 0, 10)],
    )
    assert late_facts(*case, "A").seconds_late == 0
    assert (late_facts(*case, "B").due, late_facts(*case, "B").seconds_late) == (None, 0)


def test_a_job_that_is_not_in_the_plan_is_an_error() -> None:
    case = _case([_job("A", op("A-1", {"M1": 10}))], [("A-1", "M1", 0, 0, 10)])
    with pytest.raises(ValueError, match="NOPE"):
        late_facts(*case, "NOPE")


@pytest.mark.parametrize("seed", range(0, 40))
def test_waits_always_add_up_on_generated_plans(seed: int) -> None:
    request = test_properties._sweep_request(seed)
    result = solve(request, budget_seconds=2.0)
    if not result.verified:
        pytest.skip("the baseline finds no plan for this seed")
    compiled = compile_request(request)
    for job_id in {j.id for j in compiled.problem.jobs}:
        ops = {o.id for j in compiled.problem.jobs if j.id == job_id for o in j.operations}
        if not any(a.operation_id in ops for a in result.schedule.assignments):
            continue
        for link in late_facts(compiled, result.schedule, job_id).chain:
            assert all(w.seconds > 0 for w in link.waits)
            total = link.waiting_from + sum(w.seconds for w in link.waits)
            assert total == pytest.approx(link.start, abs=1e-5)


# --- late_jobs ------------------------------------------------------------------------------------


def test_late_jobs_lists_only_the_late_ones_by_job_id() -> None:
    # Z ends 10 (due 4), A ends 30 (due 25), B is exactly on time, C has no due date
    case = _case(
        [
            _job("Z", op("Z-1", {"M1": 10}), due=4),
            _job("B", op("B-1", {"M1": 10}), due=20),
            _job("A", op("A-1", {"M1": 10}), due=25),
            _job("C", op("C-1", {"M1": 10})),
        ],
        [
            ("Z-1", "M1", 0, 0, 10),
            ("B-1", "M1", 10, 10, 20),
            ("A-1", "M1", 20, 20, 30),
            ("C-1", "M1", 30, 30, 40),
        ],
    )
    late = late_jobs(*case)
    assert late == (
        JobLateness(job_id="A", due=25, completion=30, seconds_late=5),
        JobLateness(job_id="Z", due=4, completion=10, seconds_late=6),
    )
    assert [late_facts(*case, j.job_id).seconds_late for j in late] == [5, 6]


# --- order_facts ----------------------------------------------------------------------------------


def _pair(b_ready: float = 0.0) -> tuple[CompiledProblem, Schedule]:
    # M1 has a colour changeover of 4 s; its state is red. A is red (10 s), B is blue (20 s).
    changeover = {"kind": "mismatch", "param": "color", "seconds": 4}
    return _case(
        [
            _job("A", op("A-1", {"M1": 10}, setup_params={"color": "red"}), due=50, weight_class=2),
            _job(
                "B",
                op("B-1", {"M1": 20}, setup_params={"color": "blue"}, ready_time=b_ready),
                due=30,
                weight_class=4,
            ),
        ],
        [("A-1", "M1", 0, 0, 10), ("B-1", "M1", 10, 14, 34)],
        [machine("M1", setup_function_id="S", state={"last_setup_params": {"color": "red"}})],
        setup_functions=[{"id": "S", "terms": [changeover]}],
    )


@pytest.mark.parametrize("asked", [("A-1", "B-1"), ("B-1", "A-1")])
def test_order_facts_put_the_op_that_ran_first_first(asked: tuple[str, str]) -> None:
    facts = order_facts(*_pair(), *asked)
    assert facts.machine_id == "M1"
    first, second = facts.first, facts.second
    assert (first.operation_id, first.job_id, first.start) == ("A-1", "A", 0)
    assert (first.due, first.weight, first.setup_seconds, first.run_seconds) == (50, 2, 0, 10)
    assert (second.operation_id, second.job_id, second.start) == ("B-1", "B", 10)
    assert (second.due, second.weight, second.setup_seconds, second.run_seconds) == (30, 4, 4, 20)
    assert (second.ready, second.earliest_start) == (0, 0)
    assert facts.second_ready_at_first_start


def test_order_facts_say_when_the_second_was_not_ready() -> None:
    facts = order_facts(*_pair(b_ready=3), "A-1", "B-1")
    assert (facts.second.ready, facts.second.earliest_start) == (3, 3)
    assert not facts.second_ready_at_first_start


def test_order_facts_earliest_start_waits_for_the_calendar() -> None:
    case = _case(
        [
            _job("A", op("A-1", {"M1": 10}, ready_time=20)),
            _job("B", op("B-1", {"M1": 10}, ready_time=5)),
        ],
        [("A-1", "M1", 20, 20, 30), ("B-1", "M1", 30, 30, 40)],
        [machine("M1", calendar_id="C")],
        calendars=[{"id": "C", "intervals": [(0, 8), (20, 60)]}],
    )
    facts = order_facts(*case, "A-1", "B-1")
    assert (facts.second.ready, facts.second.earliest_start) == (5, 20)
    assert facts.second_ready_at_first_start


def test_order_facts_ready_counts_predecessors() -> None:
    ops = (op("B-0", {"M2": 7}), op("B-1", {"M1": 5}, after=["B-0"]))
    case = _case(
        [_job("A", op("A-1", {"M1": 10})), _job("B", *ops)],
        [("A-1", "M1", 0, 0, 10), ("B-0", "M2", 0, 0, 7), ("B-1", "M1", 10, 10, 15)],
    )
    facts = order_facts(*case, "A-1", "B-1")
    assert facts.second.ready == 7
    assert not facts.second_ready_at_first_start


def test_order_facts_need_two_scheduled_ops_on_one_machine() -> None:
    case = _case(
        [_job("A", op("A-1", {"M1": 10})), _job("B", op("B-1", {"M2": 10}))],
        [("A-1", "M1", 0, 0, 10), ("B-1", "M2", 0, 0, 10)],
    )
    with pytest.raises(ValueError, match="same machine"):
        order_facts(*case, "A-1", "B-1")
    with pytest.raises(ValueError, match="NOPE"):
        order_facts(*case, "A-1", "NOPE")
    with pytest.raises(ValueError, match="two different"):
        order_facts(*case, "A-1", "A-1")
