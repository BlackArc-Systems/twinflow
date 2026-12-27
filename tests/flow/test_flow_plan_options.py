"""Policy settings that close the gaps to the stage 1 package: each has today's plan as default."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from _rows_shop import (
    Row,
    by_order,
    center,
    forward,
    order,
    placed,
    planned,
    policy,
    shop_rows,
    single_step_orders,
    snapshot_of,
    step,
)

from twinflow.flow.answers import PlanAnswer
from twinflow.flow.compile import to_profile
from twinflow.flow.plan import plan
from twinflow.flow.policy import PRESETS, PolicyError, policy_ref, resolve

EQUAL = (("WO-10", "60", "2026-01-09"), ("WO-9", "60", "2026-01-09"))


def _setting(section: str, **settings: Any) -> Row:
    return {"id": "default", "version": 1, section: settings}


def _engine_changes(document: Row) -> dict[str, Any]:
    """`part.field -> new value` for each engine field that a policy changes."""
    new, old = to_profile(resolve(document)), to_profile(resolve("default"))
    return {
        f"{part}.{field}": getattr(getattr(new, part), field)
        for part in ("scheduling", "erp")
        for field in type(getattr(new, part)).model_fields
        if getattr(getattr(new, part), field) != getattr(getattr(old, part), field)
    }


# --- the settings and the policy digest -----------------------------------------------------


@pytest.mark.parametrize(
    ("section", "setting", "default", "changed"),
    [
        ("solvers", "id_order", "text", "number"),
        ("horizon", "keep_past_release", False, True),
        ("horizon", "look_back_days", 0, 30),
        ("horizon", "whole_seconds", False, True),
        ("constraints", "queue_time", True, False),
    ],
)
def test_a_new_setting_is_in_the_digest_only_when_it_is_changed(
    section: str, setting: str, default: object, changed: object
) -> None:
    base = policy_ref(PRESETS["default"]).digest
    assert policy_ref(resolve(_setting(section, **{setting: default}))).digest == base
    daily = {"daily": ["edd"]} if section == "solvers" else {}
    before = policy_ref(resolve(_setting(section, **daily))).digest
    after = policy_ref(resolve(_setting(section, **daily, **{setting: changed}))).digest
    assert after != before


@pytest.mark.parametrize(
    ("section", "settings", "expected"),
    [
        ("horizon", {"keep_past_release": True}, {"erp.keep_past_release": True}),
        ("horizon", {"look_back_days": 30}, {"erp.look_back_days": 30}),
        ("horizon", {"whole_seconds": True}, {"erp.whole_seconds": True}),
        ("constraints", {"queue_time": False}, {"erp.use_queue_time": False}),
    ],
)
def test_one_setting_changes_one_engine_field(
    section: str, settings: Row, expected: dict[str, Any]
) -> None:
    assert _engine_changes(_setting(section, **settings)) == expected


def test_the_id_order_goes_to_each_solver_that_reads_it_and_to_the_builder() -> None:
    chosen = _setting("solvers", daily=["edd", "atcs->tabu"], id_order="number")
    profile = to_profile(resolve(chosen))
    number = {"id_order": "number"}
    assert profile.scheduling.method_params == {"edd": number, "atcs": number}
    assert profile.erp.id_order == "number"


def test_a_backward_plan_gets_the_rule_and_the_id_order() -> None:
    chosen = policy("critical_ratio", backward=True, solvers={"id_order": "number"})
    params = to_profile(resolve(chosen)).scheduling.method_params
    assert params["latest_finish"] == {"rule": "cr", "id_order": "number"}


def test_an_id_order_needs_a_solver_that_reads_it() -> None:
    # The default solver, `baseline`, does not read it: refused, never ignored.
    with pytest.raises(PolicyError, match="id_order_unsupported"):
        resolve(_setting("solvers", id_order="number"))


def test_an_id_order_is_refused_as_a_solver_param() -> None:
    params = {"edd": {"id_order": "number"}}
    with pytest.raises(PolicyError, match="setting_given_twice"):
        resolve(_setting("solvers", daily=["edd"], params=params))


@pytest.mark.parametrize("days", [-1, 731])
def test_the_look_back_is_bounded(days: int) -> None:
    with pytest.raises(PolicyError, match=r"horizon\.look_back_days: (greater|less)_than_equal"):
        resolve(_setting("horizon", look_back_days=days))


# --- ties by order number -------------------------------------------------------------------


@pytest.mark.parametrize("rule", ["edd", "spt", "critical_ratio"])
def test_ties_read_the_order_number_as_a_number(rule: str) -> None:
    jobs = shop_rows(**single_step_orders(*EQUAL))
    # As text, "WO-10" is before "WO-9".
    today = planned(jobs, policy(rule))
    assert by_order(today)["WO-10"] == ("01-05 08:00", "01-05 09:00")
    answer = planned(jobs, policy(rule, solvers={"id_order": "number"}))
    assert by_order(answer) == {
        "WO-9": ("01-05 08:00", "01-05 09:00"),
        "WO-10": ("01-05 09:00", "01-05 10:00"),
    }


def test_the_lower_number_also_gets_scarce_material_first() -> None:
    # Both are due on one day and need 5 pieces; 5 are in stock, 5 come on Wednesday.
    lineage = {"table": "Row", "key": ["1"]}
    need = {"item_id": "part", "qty_required": 5, "qty_issued": 0, "lineage": lineage}
    bought = {
        "order_type": "PO", "order_nbr": "PO-1", "line_nbr": "1", "vendor_id": "V-1",
        "item_id": "part", "qty_ordered": 5, "qty_received": 0, "status": "open",
        "promised_date": "2026-01-07", "receipts": [], "lineage": lineage,
    }  # fmt: skip
    stock = {"item_id": "part", "qty_available": 5, "lineage": lineage}
    shop = snapshot_of(
        shop_rows(**single_step_orders(*EQUAL, fields={"materials": [need]})),
        purchase_lines=[bought],
        inventory=[stock],
    )
    answer = plan(shop, policy(solvers={"id_order": "number"}))
    assert by_order(answer) == {
        "WO-9": ("01-05 08:00", "01-05 09:00"),
        "WO-10": ("01-07 08:00", "01-07 09:00"),
    }


# --- first in, first out --------------------------------------------------------------------


def _released(*days: str | None) -> Row:
    """WO-1, WO-2 and so on, 1 h each, released on `days`."""
    names = [f"WO-{n}" for n in range(1, len(days) + 1)]
    jobs = single_step_orders(*((wo, "60", "2026-01-09") for wo in names))
    for row, day in zip(jobs["work_orders"], days, strict=True):
        row["start"] = day
    return shop_rows(**jobs)


KEEP = {"keep_past_release": True}


def test_fifo_runs_the_order_released_first_among_released_orders() -> None:
    jobs = _released("2026-01-04", "2026-01-02", "2026-01-03")
    # Today every past release date counts as now, so the numbers decide.
    assert [row.order for row in planned(jobs, policy("fifo")).rows] == ["WO-1", "WO-2", "WO-3"]
    answer = planned(jobs, policy("fifo", horizon=KEEP))
    assert by_order(answer) == {
        "WO-2": ("01-05 08:00", "01-05 09:00"),
        "WO-3": ("01-05 09:00", "01-05 10:00"),
        "WO-1": ("01-05 10:00", "01-05 11:00"),
    }


def test_a_kept_release_date_in_the_future_still_holds_the_order_back() -> None:
    answer = planned(_released("2026-01-06", "2026-01-02"), policy("fifo", horizon=KEEP))
    assert by_order(answer) == {
        "WO-2": ("01-05 08:00", "01-05 09:00"),
        "WO-1": ("01-06 08:00", "01-06 09:00"),
    }


def test_fifo_and_late_orders_as_in_stage_1() -> None:
    # WO-2 (8 h) was released first and fills Monday, so WO-1 misses its due date.
    jobs = single_step_orders(("WO-2", "480", "2026-01-05"), ("WO-1", "60", "2026-01-05"))
    for row, day in zip(jobs["work_orders"], ("2026-01-02", "2026-01-03"), strict=True):
        row["start"] = day
    answer = planned(shop_rows(**jobs), policy("fifo", horizon=KEEP))
    assert by_order(answer)["WO-1"] == ("01-06 08:00", "01-06 09:00")
    assert [row.order for row in answer.late_orders] == ["WO-1"]


def test_kept_release_dates_need_a_date_on_each_order() -> None:
    answer = plan(snapshot_of(_released("2026-01-02", None)), policy("fifo", horizon=KEEP))
    assert (answer.status, answer.rows) == ("refused", ())
    hard = [(i.code, i.record) for i in answer.issues if i.severity == "hard"]
    assert hard == [("no_release_date", "WO-2")]


def test_a_missing_release_date_is_fine_without_the_setting() -> None:
    assert len(planned(_released("2026-01-02", None), policy("fifo")).rows) == 2


# --- queue time, wait time and routes -------------------------------------------------------


def _two_steps(**first: Any) -> Row:
    return shop_rows(
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60", move_minutes="15", **first),
            step("RST-2", "RTG-1", 20, "60", center="WC-2", queue_minutes="60"),
        ],
    )


def test_the_next_step_waits_for_wait_and_move_time() -> None:
    # RST-1 ends at 09:00. 30 min wait + 15 min move = 09:45; with the 60 min queue 10:45.
    rows = _two_steps(wait_minutes="30")
    without = planned(rows, policy(constraints={"queue_time": False}))
    assert placed(without)[("WO-1", "RST-2")] == ("01-05 09:45", "01-05 10:45")
    assert placed(planned(rows, policy()))[("WO-1", "RST-2")] == ("01-05 10:45", "01-05 11:45")


def test_the_queue_time_of_a_first_step_is_left_out_too() -> None:
    rows = shop_rows(routing_steps=[step("RST-1", "RTG-1", 10, "60", queue_minutes="60")])
    assert by_order(planned(rows, policy()))["WO-1"] == ("01-05 09:00", "01-05 10:00")
    answer = planned(rows, policy(constraints={"queue_time": False}))
    assert by_order(answer)["WO-1"] == ("01-05 08:00", "01-05 09:00")


def test_named_predecessors_let_steps_run_in_parallel() -> None:
    # RST-1 ends at 09:00 and RST-2 at 10:00, so RST-3 starts at 10:00.
    answer = forward(
        work_centers=[center(machines=2)],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60"),
            step("RST-2", "RTG-1", 20, "120", predecessors=[]),
            step("RST-3", "RTG-1", 30, "60", predecessors=["RST-1", "RST-2"]),
        ],
    )
    times = placed(answer)
    assert times[("WO-1", "RST-1")] == ("01-05 08:00", "01-05 09:00")
    assert times[("WO-1", "RST-2")] == ("01-05 08:00", "01-05 10:00")
    assert times[("WO-1", "RST-3")] == ("01-05 10:00", "01-05 11:00")


def test_a_cycle_of_predecessors_is_refused_with_the_order_number() -> None:
    rows = shop_rows(
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60", predecessors=["RST-2"]),
            step("RST-2", "RTG-1", 20, "60", predecessors=["RST-1"]),
        ]
    )
    answer = plan(snapshot_of(rows), policy())
    assert (answer.status, answer.rows) == ("refused", ())
    hard = [(i.code, i.record) for i in answer.issues if i.severity == "hard"]
    assert hard == [("predecessor_cycle", "WO-1")]


def test_an_unknown_predecessor_is_refused_with_the_step_number() -> None:
    rows = shop_rows(routing_steps=[step("RST-1", "RTG-1", 10, "60", predecessors=["RST-9"])])
    answer = plan(snapshot_of(rows), policy())
    hard = [(i.code, i.record) for i in answer.issues if i.severity == "hard"]
    assert hard == [("unknown_predecessor", "WO-1 RST-1")]


# --- whole seconds --------------------------------------------------------------------------

WHOLE = {"whole_seconds": True}


def test_part_seconds_round_up() -> None:
    # 100 min / 0.9 = 6666.67 s, so 6667 s: 1 h 51 min 7 s.
    rows = shop_rows(
        work_centers=[center(efficiency="90")], routing_steps=[step("RST-1", "RTG-1", 10, "100")]
    )
    (row,) = planned(rows, policy(horizon=WHOLE)).rows
    assert row.finish == "2026-01-05T09:51:07+00:00"
    (row,) = planned(rows, policy()).rows
    assert row.finish == "2026-01-05T09:51:06.666667+00:00"


def _uneven_shop() -> Row:
    """Three orders on a two step route. Every time in it has part seconds."""
    return shop_rows(
        work_centers=[center(efficiency="90"), center("WC-2", efficiency="70")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "100", move_minutes="1.01"),
            step("RST-2", "RTG-1", 20, "50", center="WC-2", queue_minutes="0.51"),
        ],
        work_orders=[order(f"WO-{n}", "RTG-1", "2026-01-07") for n in (1, 2, 3)],
    )


def _stored(answer: PlanAnswer) -> PlanAnswer:
    """The plan after a database that keeps whole seconds only."""
    data = answer.model_dump(mode="json")
    for row in data["rows"]:
        for name in ("start", "setup_end", "finish"):
            row[name] = datetime.fromisoformat(row[name]).isoformat(timespec="seconds")
    return PlanAnswer.model_validate(data)


@pytest.mark.parametrize("backward", [False, True])
def test_a_stored_whole_second_plan_comes_back_frozen_and_nothing_moves(backward: bool) -> None:
    # Work is due within 64 h, so a window of 72 h freezes every step.
    chosen = policy(backward=backward, horizon=WHOLE, reschedule={"frozen_hours": 72})
    first = planned(_uneven_shop(), chosen)
    stored = _stored(first)
    assert stored.rows == first.rows  # nothing was cut off
    again = planned(_uneven_shop(), chosen, previous_plan=stored)
    assert len(again.rows) == 6
    assert again.rows == first.rows
    assert again.released_from_frozen == ()
