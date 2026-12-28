"""The release gate and `buffer_ratios` in every job that plans: plan, react and what_if.

`AS_OF` is noon, and one press is always open. WO-1 has 10 h of work and is due in 60 h, so
ratio 1 releases it at 60 - 20 = 40 h: 2026-10-07 at 04:00.
"""

from __future__ import annotations

from typing import Any

import pytest
from _flow_shop import AS_OF, Data, order, snapshot, step

from twinflow.erp.build import build_problem_from_erp
from twinflow.erp.schema import ErpSnapshot
from twinflow.flow.answers import PlanAnswer, source_for
from twinflow.flow.compile import to_profile
from twinflow.flow.explain import explain_late
from twinflow.flow.plan import plan
from twinflow.flow.policy import resolve
from twinflow.flow.reschedule import Periodic, Rush, react
from twinflow.flow.scenarios import Scenario, what_if
from twinflow.scheduling import LockOverride

NOW = AS_OF
AT_40_H = "2026-10-07T04:00:00+00:00"
DUE = "2026-10-07"
GATE = {"release_rule": "buffer_gate", "buffer_ratio": 1.0}
JOBS = ("plan", "react", "what_if")
OLD_PLAN = Periodic(hours_since_last_plan=1000)


def _policy(flow_control: Data | None = None, **reschedule: Any) -> dict[str, Any]:
    policy: dict[str, Any] = {
        "id": "shop",
        "version": 1,
        "solvers": {job: ["edd"] for job in ("daily", "what_if", "reschedule")},
        "reschedule": reschedule,
    }
    return policy if flow_control is None else {**policy, "flow_control": flow_control}


def _planned(number: str, due: str | None, *steps: Data, **extra: Any) -> Data:
    return order(number, due, *steps, **{"status": "planned", **extra})


def _one() -> ErpSnapshot:
    return snapshot(_planned("WO-1", DUE, step("10", 10)))


def _answer(job: str, shop: ErpSnapshot, policy: Any, **options: Any) -> PlanAnswer:
    """The plan of one job. `react` replaces a plan that was made without the gate."""
    if job == "plan":
        return plan(shop, policy, **options)
    if job == "what_if":
        return what_if(shop, policy, [], **options).base
    return react(shop, plan(shop, _policy()), [OLD_PLAN], policy, **options).plan


def _starts(answer: PlanAnswer) -> dict[str, str]:
    """Start of the first step of each order."""
    assert answer.status == "planned", answer.issues
    starts: dict[str, str] = {}
    for row in answer.rows:
        starts[row.order] = min(row.start, starts.get(row.order, row.start))
    return starts


# --- every job -----------------------------------------------------------------------------------


@pytest.mark.parametrize("job", JOBS)
def test_the_gate_holds_an_unreleased_order(job: str) -> None:
    assert _starts(_answer(job, _one(), _policy(GATE))) == {"WO-1": AT_40_H}


@pytest.mark.parametrize("job", JOBS)
def test_the_ratio_of_an_order_reaches_the_plan(job: str) -> None:
    # 60 - 10 x (1 + 2) = 30 h from now
    answer = _answer(job, _one(), _policy(GATE), buffer_ratios={"WO-1": 2.0})
    assert _starts(answer) == {"WO-1": "2026-10-06T18:00:00+00:00"}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("ratio", [0.0, -1.0, 100.5])
def test_a_ratio_outside_the_limits_is_refused(job: str, ratio: float) -> None:
    answer = _answer(job, _one(), _policy(GATE), buffer_ratios={"WO-1": ratio})
    assert (answer.status, answer.rows) == ("refused", ())
    assert ("buffer_ratio_invalid", "WO-1") in {(i.code, i.record) for i in answer.issues}


@pytest.mark.parametrize("job", ["react", "what_if"])
def test_a_gated_job_leaves_queue_time_out(job: str) -> None:
    # Two steps of 5 h: 40 to 50 h. With the 36 h of queue the order ends at 86 h
    route = step("10", 5), step("20", 5, queue_seconds=36 * 3600.0)
    answer = _answer(job, snapshot(_planned("WO-1", DUE, *route)), _policy(GATE))
    assert _starts(answer) == {"WO-1": AT_40_H}
    assert max(row.finish for row in answer.rows) == "2026-10-07T14:00:00+00:00"


@pytest.mark.parametrize("job", ["react", "what_if"])
def test_an_order_without_a_ratio_is_named_by_every_job(job: str) -> None:
    answer = _answer(job, _one(), _policy({"release_rule": "buffer_gate"}))
    assert _starts(answer) == {"WO-1": NOW}
    named = [(i.record, i.severity) for i in answer.issues if i.code == "buffer_ratio_missing"]
    assert named == [("WO-1", "soft")]


# --- scenarios -----------------------------------------------------------------------------------


def test_a_scenario_turns_the_gate_on() -> None:
    changes = {"flow_control.release_rule": "buffer_gate", "flow_control.buffer_ratio": 1.0}
    answer = what_if(_one(), _policy(), [Scenario(name="gate", changes=changes)])
    (result,) = answer.scenarios
    assert (_starts(answer.base), _starts(result.plan)) == ({"WO-1": NOW}, {"WO-1": AT_40_H})
    assert not result.same_as_base


def test_a_scenario_changes_the_buffer() -> None:
    longer = Scenario(name="longer buffer", changes={"flow_control.buffer_ratio": 2.0})
    (result,) = what_if(_one(), _policy(GATE), [longer]).scenarios
    assert _starts(result.plan) == {"WO-1": "2026-10-06T18:00:00+00:00"}
    assert not result.same_as_base


def test_the_ratio_of_an_order_holds_in_every_scenario() -> None:
    longer = Scenario(name="longer buffer", changes={"flow_control.buffer_ratio": 2.0})
    # Its own ratio 0.5 wins over both policies: 60 - 15 = 45 h
    answer = what_if(_one(), _policy(GATE), [longer], buffer_ratios={"WO-1": 0.5})
    plans = answer.base, answer.scenarios[0].plan
    assert [_starts(made) for made in plans] == [{"WO-1": "2026-10-07T09:00:00+00:00"}] * 2


# --- work that the gate leaves alone -------------------------------------------------------------


@pytest.mark.parametrize("on_rush", ["insert", "replan"])
def test_the_gate_does_not_hold_the_rush_order(on_rush: str) -> None:
    """WO-9 (2 h, due in 36 h) would wait until 32 h. WO-1 keeps its own release date."""
    policy = _policy(GATE, on_rush=on_rush)
    rush = _planned("WO-9", "2026-10-06", step("10", 2), rush=True)
    shop = snapshot(_planned("WO-1", DUE, step("10", 10)), rush)
    answer = react(shop, plan(_one(), policy), [Rush(order="WO-9")], policy)
    assert _starts(answer.plan) == {"WO-9": NOW, "WO-1": AT_40_H}


def _two() -> ErpSnapshot:
    """WO-1 as always. WO-2 has 4 h of work: released at 60 - 8 = 52 h."""
    return snapshot(_planned("WO-1", DUE, step("10", 10)), _planned("WO-2", DUE, step("10", 4)))


AT_52_H = "2026-10-07T16:00:00+00:00"


@pytest.mark.parametrize("job", JOBS)
def test_a_locked_step_stays_where_the_planner_put_it(job: str) -> None:
    lock = LockOverride(
        id="LOCK-1",
        fact_ref="call",
        reason="the customer comes to watch",
        hardness="hard",
        operation_id="WO-1:10",
        machine_id="PRESS-1",
        start=5 * 3600.0,
    )
    answer = _answer(job, _two(), _policy(GATE), overrides=[lock])
    assert _starts(answer) == {"WO-1": "2026-10-05T17:00:00+00:00", "WO-2": AT_52_H}


@pytest.mark.parametrize("job", ["plan", "react"])
@pytest.mark.parametrize(("frozen_hours", "start"), [(0, AT_40_H), (1, NOW)])
def test_a_frozen_step_keeps_its_place(job: str, frozen_hours: float, start: str) -> None:
    """The plan before the gate was on starts WO-1 now and WO-2 at 10 h."""
    policy = _policy(GATE, frozen_hours=frozen_hours)
    before = {"previous_plan": plan(_two(), _policy())} if job == "plan" else {}
    answer = _answer(job, _two(), policy, **before)
    assert _starts(answer) == {"WO-1": start, "WO-2": AT_52_H}
    assert answer.released_from_frozen == ()


@pytest.mark.parametrize("job", JOBS)
def test_a_running_step_of_an_unreleased_order_goes_on(job: str) -> None:
    running = step("10", 10, status="in_process", current_machine_id="PRESS-1")
    shop = snapshot(_planned("WO-1", DUE, running), _planned("WO-2", DUE, step("10", 4)))
    assert _starts(_answer(job, shop, _policy(GATE))) == {"WO-1": NOW, "WO-2": AT_52_H}


# --- late causes ---------------------------------------------------------------------------------


def _causes(shop: ErpSnapshot) -> list[tuple[str, str | None, str]]:
    answer = plan(shop, _policy(GATE))
    assert [late.order for late in answer.late_orders] == ["WO-1"]
    chain = explain_late(answer, "WO-1", _policy(GATE)).chain
    return sorted((link.cause, link.record, link.hours) for link in chain)


def test_the_wait_for_the_gate_is_a_release_cause() -> None:
    # The gate opens at 40 h. WO-2 holds the press until 55 h, so WO-1 ends at 65 h, 5 h late
    shop = snapshot(
        _planned("WO-1", DUE, step("10", 10)), order("WO-2", "2026-10-31", step("10", 55))
    )
    assert _causes(shop) == [("job_ahead", "WO-2", "15.000"), ("release", "WO-1", "40.000")]


def test_the_gate_is_a_cause_on_every_first_step_of_a_branched_route() -> None:
    # The longest path is 11 h and the work is 12 h: the gate opens at 60 - 11 - 12 = 37 h.
    # WO-2 holds the press until 55 h, so step 20 ends at 65 h and step 30 at 66 h, 6 h late
    route = (
        step("10", 1, "CUT", predecessors=[]),
        step("20", 10, "PRESS", predecessors=[]),
        step("30", 1, "PACK", predecessors=["10", "20"]),
    )
    shop = snapshot(
        _planned("WO-1", DUE, *route),
        order("WO-2", "2026-10-31", step("10", 55)),
        machines={"CUT-1": "CUT", "PRESS-1": "PRESS", "PACK-1": "PACK"},
    )
    assert _causes(shop) == [("job_ahead", "WO-2", "18.000"), ("release", "WO-1", "37.000")]


def test_material_after_the_gate_takes_only_the_rest_of_the_wait() -> None:
    # The gate opens at 40 h. The steel comes at 60 h, so WO-1 ends at 70 h, 10 h late
    items = [
        {"id": name, "uom": "piece", "attributes": {}, "lineage": {"table": "Item", "key": [name]}}
        for name in ("bracket", "steel")
    ]
    need = {
        "item_id": "steel",
        "qty_required": 5.0,
        "qty_issued": 0.0,
        "lineage": {"table": "Material", "key": ["steel"]},
    }
    bought = {
        "order_type": "PO",
        "order_nbr": "PO-7",
        "line_nbr": "1",
        "vendor_id": "V-1",
        "item_id": "steel",
        "qty_ordered": 5.0,
        "qty_received": 0.0,
        "status": "open",
        "promised_date": "2026-10-08",
        "receipts": [],
        "lineage": {"table": "Purchase", "key": ["PO-7", "1"]},
    }
    waiting = _planned("WO-1", DUE, step("10", 10), materials=[need])
    shop = snapshot(waiting, items=items, purchase_lines=[bought])
    assert _causes(shop) == [("material", "PO-7", "20.000"), ("release", "WO-1", "40.000")]


# --- run ids -------------------------------------------------------------------------------------


@pytest.mark.parametrize("job", JOBS)
def test_a_run_id_changes_with_the_ratios_only_when_they_are_given(job: str) -> None:
    def run_id(**options: Any) -> str:
        return _answer(job, _one(), _policy(), **options).source.run_id

    assert run_id(buffer_ratios=None) == run_id()
    given = {run_id(buffer_ratios={"WO-1": ratio}) for ratio in (1.0, 2.0)}
    assert len(given | {run_id()}) == 3


def test_without_ratios_the_run_id_is_the_one_of_today() -> None:
    policy = resolve(_policy())
    inputs = {
        "snapshot": build_problem_from_erp(_one(), to_profile(policy, "daily")).snapshot_digest,
        "job": "daily",
        "pipelines": None,
        "previous": None,
        "k_table": None,
        "overrides": [],
        "seed": 0,
    }
    today = source_for(_one(), policy, "daily", inputs).run_id
    assert plan(_one(), policy, buffer_ratios=None).source.run_id == today
