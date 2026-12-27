"""`plan()`: a verified plan with times, late orders and its source, or named issues."""

from __future__ import annotations

import json
from typing import Any

import pytest
from _flow_shop import daily_hours, equal_orders, expedite, order, snapshot, step, three_orders

import twinflow
from twinflow.flow.answers import PlanAnswer
from twinflow.flow.plan import plan
from twinflow.flow.policy import policy_ref, resolve
from twinflow.scheduling.learning.ktable import KEntry, KTable


def _policy(**sections: Any) -> dict[str, Any]:
    return {"id": "shop", "version": 1, **sections}


def _starts(answer: PlanAnswer) -> list[tuple[str, str]]:
    return [(row.order, row.start) for row in answer.rows]


def test_due_date_basic_runs_the_earliest_due_order_first() -> None:
    answer = plan(three_orders(), "due_date_basic")
    # 6 h, then 8 h, then 4 h on one press from noon
    assert _starts(answer) == [
        ("WO-3", "2026-10-05T12:00:00+00:00"),
        ("WO-2", "2026-10-05T18:00:00+00:00"),
        ("WO-1", "2026-10-06T02:00:00+00:00"),
    ]
    first = answer.rows[0]
    assert (first.step, first.center, first.machine) == ("10", "PRESS", "PRESS-1")
    assert (first.setup_end, first.finish) == (
        "2026-10-05T12:00:00+00:00",
        "2026-10-05T18:00:00+00:00",
    )
    assert (answer.status, answer.late_orders) == ("planned", ())


def test_late_orders_carry_due_finish_and_the_engines_seconds() -> None:
    # due at the end of October 5 (midnight); 14 h of work from noon ends at 02:00
    answer = plan(snapshot(order("WO-1", "2026-10-05", step("10", 14))))
    (late,) = answer.late_orders
    assert (late.order, late.due, late.finish, late.seconds_late) == (
        "WO-1",
        "2026-10-06T00:00:00+00:00",
        "2026-10-06T02:00:00+00:00",
        "7200.000",
    )


def test_times_are_plant_local_across_a_clock_change() -> None:
    # Chicago leaves daylight time on 2026-11-01 at 02:00: 4 h after 23:00 -05:00 is 02:00 -06:00
    shop = snapshot(
        order("WO-1", "2026-11-05", step("10", 4)),
        as_of="2026-10-31T23:00:00-05:00",
        plant_timezone="America/Chicago",
    )
    (row,) = plan(shop).rows
    assert (row.start, row.finish) == ("2026-10-31T23:00:00-05:00", "2026-11-01T02:00:00-06:00")


def test_metrics_are_the_engines_values_as_decimal_strings() -> None:
    metrics = plan(three_orders(), "due_date_basic").metrics
    assert metrics["makespan"] == "64800.000"
    assert metrics["tardy_count"] == "0.000"


def test_the_source_names_engine_method_time_and_policy() -> None:
    source = plan(three_orders(), "due_date_basic").source
    assert (source.engine, source.version) == ("twinflow", twinflow.__version__)
    assert (source.method, source.as_of) == ("daily/edd", "2026-10-05T12:00:00+00:00")
    assert source.policy == policy_ref(resolve("due_date_basic"))


def test_the_run_id_follows_the_inputs() -> None:
    base = plan(three_orders()).source.run_id
    assert plan(three_orders()).source.run_id == base
    assert plan(three_orders(), seed=1).source.run_id != base
    assert plan(three_orders(), _policy()).source.run_id != base
    other = snapshot(order("WO-1", "2026-10-07", step("10", 5)))
    assert plan(other).source.run_id != base


def test_no_float_leaves_in_the_json_and_the_answer_reads_back() -> None:
    answer = plan(three_orders())
    body = answer.model_dump_json()

    def refuse(text: str) -> None:
        raise AssertionError(f"float {text} in the answer")

    json.loads(body, parse_float=refuse)
    assert PlanAnswer.model_validate_json(body).rows == answer.rows


def test_a_blocked_snapshot_gives_named_issues_and_no_rows() -> None:
    bad = snapshot(order("WO-1", "2026-10-07", step("10", 4, center="NOWHERE")))
    answer = plan(bad)
    assert (answer.status, answer.rows, answer.metrics) == ("refused", (), {})
    assert any(found.severity == "hard" for found in answer.issues)


def test_a_plan_the_engine_cannot_verify_is_refused_with_the_reason() -> None:
    # 14 h of work, and the one planned day is open for 2 h
    shop = snapshot(order("WO-1", "2026-10-07", step("10", 14)), calendar=daily_hours(12, 14))
    answer = plan(shop, _policy(horizon={"days": 1, "hard": True}))
    assert (answer.status, answer.rows) == ("refused", ())
    assert "no_verified_candidate" in {found.code for found in answer.issues}


def test_learning_from_a_table_needs_the_table() -> None:
    policy = _policy(solvers={"daily": ["atcs"], "learning": "table"})
    answer = plan(three_orders(), policy)
    assert answer.status == "refused"
    assert [found.code for found in answer.issues] == ["k_table_missing"]


def test_a_daily_plan_keeps_the_frozen_window_of_the_released_plan() -> None:
    released = plan(three_orders(), _policy(solvers={"daily": ["spt"]}))
    assert released.rows[0].order == "WO-1"
    solvers = {"daily": ["edd"]}
    frozen = _policy(solvers=solvers, reschedule={"frozen_hours": 1})
    assert plan(three_orders(), frozen, previous_plan=released).rows[0].order == "WO-1"
    free = _policy(solvers=solvers)
    assert plan(three_orders(), free, previous_plan=released).rows[0].order == "WO-3"


def test_a_refused_plan_cannot_be_the_previous_plan() -> None:
    refused = plan(snapshot(order("WO-1", "2026-10-07", step("10", 4, center="NOWHERE"))))
    answer = plan(three_orders(), previous_plan=refused)
    assert [issue.code for issue in answer.issues] == ["previous_plan_refused"]


@pytest.mark.parametrize(("tier", "first"), [(4, "WO-3"), (2, "WO-3"), (1, "WO-1")])
def test_an_expedited_order_moves_up_by_its_tier(tier: int, first: str) -> None:
    policy = _policy(solvers={"daily": ["wspt"]}, objective={"expedite_tier": tier})
    assert plan(equal_orders(), policy).rows[0].order == "WO-1"
    answer = plan(equal_orders(), policy, overrides=[expedite("WO-3")])
    assert answer.rows[0].order == first
    assert answer.source.run_id != plan(equal_orders(), policy).source.run_id


def test_an_override_for_an_unknown_order_is_refused_by_name() -> None:
    answer = plan(equal_orders(), overrides=[expedite("WO-9")])
    assert answer.status == "refused"
    assert any("WO-9" in issue.message for issue in answer.issues)


@pytest.mark.parametrize(("swap", "vendors"), [("when_faster", ["PLATE-B"]), ("never", [])])
def test_a_vendor_swap_is_shown_with_its_reason(swap: str, vendors: list[str]) -> None:
    outside = {"vendor_id": "PLATE-A", "lead_seconds": 432_000.0}
    faster = [{"vendor_id": "PLATE-B", "lead_seconds": 172_800.0}]
    plating = step("20", 0, options=[], outside=outside, outside_alternates=faster)
    lineage = {"table": "Vendor", "key": ["V"]}
    shop = snapshot(
        order("WO-1", "2026-10-20", step("10", 1), plating, step("30", 1)),
        vendors=[{"id": name, "lineage": lineage} for name in ("PLATE-A", "PLATE-B")],
    )
    answer = plan(shop, _policy(constraints={"outside_vendor_swap": swap}))
    assert [row.to_vendor for row in answer.vendor_swaps] == vendors
    if vendors:
        (row,) = answer.vendor_swaps
        assert (row.order, row.step, row.from_vendor) == ("WO-1", "20", "PLATE-A")
        assert (row.from_lead_seconds, row.to_lead_seconds) == ("432000.000", "172800.000")
        assert row.reason == (
            "PLATE-B takes 48.00 hours and PLATE-A takes 120.00 hours; "
            "constraints.outside_vendor_swap = when_faster."
        )
        # 1 h of work, 48 h outside, then the last step
        assert answer.rows[-1].start == "2026-10-07T13:00:00+00:00"


def test_a_given_table_sets_the_atcs_constants_only_when_learning_is_on() -> None:
    entry = KEntry(tau=0.5, R=0.5, eta=0.5, m=1, K1=2.0, K2=0.5)
    table = KTable(entries=(entry,))

    def source(learning: str) -> set[str]:
        policy = _policy(solvers={"daily": ["atcs"], "learning": learning})
        evidence = plan(three_orders(), policy, k_table=table).evidence
        assert evidence is not None
        return {run.source for run in evidence.schedule.atcs_runs}

    assert source("table") == {"table"}
    assert source("off") == {"formula"}


def test_a_campaign_limit_breaks_a_run_of_one_setup_family() -> None:
    def painted(number: str, color: str) -> dict[str, Any]:
        return order(number, "2026-10-09", step("10", 1, setup_params={"color": color}))

    shop = snapshot(*(painted(f"WO-{n}", "red") for n in range(1, 5)), painted("WO-5", "blue"))
    fifo = {"daily": ["edd"], "what_if": ["edd"], "reschedule": ["edd"]}

    def sequence(**constraints: Any) -> list[str]:
        policy = _policy(
            solvers=fifo,
            reschedule={"on_rush": "replan"},
            setups={"family_param": "color"},
            constraints=constraints,
        )
        return [row.order for row in plan(shop, policy).rows]

    assert sequence() == ["WO-1", "WO-2", "WO-3", "WO-4", "WO-5"]
    assert sequence(max_family_campaign=2) == ["WO-1", "WO-2", "WO-5", "WO-3", "WO-4"]


@pytest.mark.parametrize("name", ["default", "due_date_basic"])
def test_presets_plan_every_open_step(name: str) -> None:
    assert len(plan(three_orders(), name).rows) == 3
