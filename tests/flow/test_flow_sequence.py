"""`sequence`: the ordered queue of one work center, checked against hand calculations.

`sequence(snapshot, center, rule="edd", policy="default")` answers "what runs next here?".
Numbers leave as decimal strings with 4 places. Names are fixed in INTERFACES-sequence.md.
"""

from __future__ import annotations

import json
from decimal import ROUND_UP, localcontext
from typing import Any

import pytest
from _rows_shop import Row, center, order, shop_rows, single_step_orders, snapshot_of, step

import twinflow
from twinflow import flow
from twinflow.erp.schema import ErpSnapshot

RULES = ("edd", "spt", "critical_ratio", "fifo")


def sequence(shop: ErpSnapshot, *args: Any, **options: Any) -> Any:
    """`flow.sequence`, looked up at the call, so that each test fails on its own without it."""
    return flow.sequence(shop, *args, **options)


def _rows(**changes: Any) -> Row:
    """Three jobs waiting at WC-1. Hours of work: WO-1 2, WO-2 4, WO-3 1."""
    jobs = single_step_orders(
        ("WO-1", "120", "2026-01-09"), ("WO-2", "240", "2026-01-07"), ("WO-3", "60", "2026-01-08")
    )
    for row, released in zip(
        jobs["work_orders"], ("2026-01-01", "2026-01-02", "2026-01-03"), strict=True
    ):
        row["start"] = released
    return shop_rows(**{**jobs, **changes})


def _queue(rule: str = "edd", **changes: Any) -> Any:
    answer = sequence(snapshot_of(_rows(**changes)), "WC-1", rule)
    assert answer.status == "listed", answer.issues
    return answer


def _numbers(answer: Any) -> list[str]:
    return [row.order for row in answer.rows]


def _refusal(center_number: str = "WC-1", rule: str = "edd", **changes: Any) -> Any:
    answer = sequence(snapshot_of(_rows(**changes)), center_number, rule)
    assert (answer.status, answer.rows, answer.not_ready) == ("refused", (), ())
    (found,) = [issue for issue in answer.issues if issue.severity == "hard"]
    return found


# --- the stage 1 cases, with the same numbers -----------------------------------------------


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("edd", ["WO-2", "WO-3", "WO-1"]),
        ("spt", ["WO-3", "WO-1", "WO-2"]),
        ("fifo", ["WO-1", "WO-2", "WO-3"]),
        # Due at the end of the due day: 112 h / 2 h = 56, 64 / 4 = 16, 88 / 1 = 88.
        ("critical_ratio", ["WO-2", "WO-1", "WO-3"]),
    ],
)
def test_each_rule_orders_the_queue(rule: str, expected: list[str]) -> None:
    assert _numbers(_queue(rule)) == expected


def test_critical_ratio_values_are_shown_only_for_that_rule() -> None:
    rows = _queue("critical_ratio").model_dump(mode="json")["rows"]
    assert [row["critical_ratio"] for row in rows] == ["16.0000", "56.0000", "88.0000"]
    assert [row.critical_ratio for row in _queue().rows] == [None, None, None]


def test_row_shape_and_decimal_strings() -> None:
    assert _queue().model_dump(mode="json")["rows"][0] == {
        "order": "WO-2",
        "step": "RST-WO-2",
        "due": "2026-01-07",
        "hours": "4.0000",
        "critical_ratio": None,
    }


def test_critical_ratio_counts_the_work_after_this_step() -> None:
    # 112 h left; 2 h here plus 5 h at the next center = 16.
    answer = _queue(
        "critical_ratio",
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "120"),
            step("RST-2", "RTG-1", 20, "300", center="WC-2"),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09")],
    )
    assert answer.rows[0].critical_ratio == "16.0000"


def test_overdue_critical_ratio_is_negative_and_first() -> None:
    jobs = single_step_orders(("WO-1", "60", "2026-01-05"), ("WO-2", "60", "2026-01-03"))
    answer = _queue("critical_ratio", **jobs)
    assert _numbers(answer) == ["WO-2", "WO-1"]
    # Due 2026-01-04 00:00 is 32 h before Monday 08:00; 1 h of work.
    assert answer.rows[0].critical_ratio == "-32.0000"


def test_no_work_left_has_no_ratio_and_goes_last() -> None:
    jobs = single_step_orders(("WO-1", "0", "2026-01-05"), ("WO-2", "60", "2026-02-20"))
    answer = _queue("critical_ratio", **jobs)
    assert [(row.order, row.critical_ratio is None) for row in answer.rows] == [
        ("WO-2", False),
        ("WO-1", True),
    ]


def test_no_work_left_goes_last_even_when_it_is_overdue() -> None:
    jobs = single_step_orders(("WO-1", "0", "2026-01-02"), ("WO-2", "60", "2026-02-20"))
    assert _numbers(_queue("critical_ratio", **jobs)) == ["WO-2", "WO-1"]


@pytest.mark.parametrize("rule", RULES)
def test_ties_break_by_order_number_read_as_a_number(rule: str) -> None:
    jobs = single_step_orders(
        *((wo, "60", "2026-01-09") for wo in ("WO-10", "WO-9", "WO-100")), start="2026-01-02"
    )
    assert _numbers(_queue(rule, **jobs)) == ["WO-9", "WO-10", "WO-100"]


def test_efficiency_and_setup_change_the_hours() -> None:
    # (30 setup + 2 x 105 run) minutes = 4 h of standard work; at 80 percent it takes 5 h.
    answer = _queue(
        work_centers=[center(efficiency="80")],
        routing_steps=[step("RST-1", "RTG-1", 10, "105", setup_minutes="30")],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09", open_quantity="200")],
    )
    assert answer.rows[0].hours == "5.0000"


def test_steps_that_cannot_start_yet_are_listed_with_the_reason() -> None:
    answer = _queue(
        routing_steps=[step("RST-1", "RTG-1", 10, "60"), step("RST-2", "RTG-1", 20, "60")],
        work_orders=[
            order("WO-1", "RTG-1", "2026-01-09"),
            order("WO-2", "RTG-1", "2026-01-09", completed_steps=["RST-1"]),
            order("WO-3", "RTG-1", "2026-01-09", start="2026-01-06"),
        ],
    )
    assert [(r.order, r.step) for r in answer.rows] == [("WO-1", "RST-1"), ("WO-2", "RST-2")]
    assert [(n.order, n.step, n.reason) for n in answer.not_ready] == [
        ("WO-1", "RST-2", "waits for step RST-1"),
        ("WO-3", "RST-1", "work order starts 2026-01-06"),
        ("WO-3", "RST-2", "waits for step RST-1"),
    ]


def test_a_far_future_placeholder_due_date_is_accepted() -> None:
    answer = _queue(**single_step_orders(("WO-1", "60", "9999-12-31")))
    assert answer.rows[0].due == "9999-12-31"


def test_the_callers_decimal_settings_do_not_change_the_answer() -> None:
    shop = snapshot_of(_rows(work_centers=[center(efficiency="87.5")]))
    expected = sequence(shop, "WC-1", "critical_ratio")
    with localcontext(prec=2, rounding=ROUND_UP):
        assert sequence(shop, "WC-1", "critical_ratio") == expected


def test_source_block() -> None:
    source = _queue("spt").source
    assert (source.engine, source.version) == ("twinflow", twinflow.__version__)
    assert source.method == "sequence/spt"
    assert source.as_of == "2026-01-05T08:00:00+00:00"
    assert source.policy == flow.policy_ref(flow.resolve("default"))
    assert len(source.run_id) == 64


# --- refusals -------------------------------------------------------------------------------


def test_an_unknown_center_is_refused_by_number() -> None:
    found = _refusal("WC-7")
    assert (found.code, found.record) == ("unknown_work_center", "WC-7")


def test_an_unknown_rule_is_refused_and_lists_the_known_ones() -> None:
    found = _refusal(rule="magic")
    assert found.code == "unknown_rule"
    assert "known: critical_ratio, edd, fifo, spt" in found.message


def test_fifo_needs_the_release_date_of_each_waiting_order() -> None:
    found = _refusal(rule="fifo", **single_step_orders(("WO-1", "60", "2026-01-09")))
    assert (found.code, found.record) == ("no_release_date", "WO-1")


def test_fifo_does_not_ask_for_the_date_of_an_order_at_another_center() -> None:
    answer = _queue(
        "fifo",
        work_centers=[center(), center("WC-2")],
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60"),
            step("RST-2", "RTG-2", 10, "60", center="WC-2"),
        ],
        work_orders=[
            order("WO-1", "RTG-1", "2026-01-09", start="2026-01-02"),
            order("WO-2", "RTG-2", "2026-01-09"),
        ],
    )
    assert _numbers(answer) == ["WO-1"]


def test_a_snapshot_with_a_hard_problem_is_refused() -> None:
    lost = [step("RST-1", "RTG-1", 10, "60", center="WC-9")]
    shop = snapshot_of(
        _rows(routing_steps=lost, work_orders=[order("WO-1", "RTG-1", "2026-01-09")])
    )
    answer = sequence(shop, "WC-1")
    assert (answer.status, answer.rows) == ("refused", ())
    assert "unknown_work_center" in {issue.code for issue in answer.issues}


# --- what the old package did not cover -----------------------------------------------------


def test_an_order_without_a_due_date_goes_last_and_is_named() -> None:
    jobs = single_step_orders(("WO-1", "60", None), ("WO-2", "60", "2026-01-09"))
    answer = _queue(**jobs)
    assert [(row.order, row.due) for row in answer.rows] == [
        ("WO-2", "2026-01-09"),
        ("WO-1", None),
    ]
    assert [(i.code, i.severity, i.record) for i in answer.issues] == [
        ("no_due_date", "soft", "WO-1")
    ]


def test_work_left_counts_only_the_steps_that_follow() -> None:
    # RST-1 (1 h) and RST-2 (2 h) run side by side, then RST-3 (1 h). 112 h left.
    # RST-1: 112 / (1 + 1) = 56. RST-2: 112 / (2 + 1) = 37.3333. RST-2 does not follow RST-1.
    answer = _queue(
        "critical_ratio",
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60"),
            step("RST-2", "RTG-1", 20, "120", predecessors=[]),
            step("RST-3", "RTG-1", 30, "60", predecessors=["RST-1", "RST-2"]),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09")],
    )
    assert [(row.step, row.critical_ratio) for row in answer.rows] == [
        ("RST-2", "37.3333"),
        ("RST-1", "56.0000"),
    ]
    assert [n.reason for n in answer.not_ready] == ["waits for step RST-1, RST-2"]


def test_a_step_after_a_vendor_step_waits_for_the_vendor_step() -> None:
    answer = _queue(
        routing_steps=[
            step("RST-1", "RTG-1", 10, "60"),
            step("RST-2", "RTG-1", 20, "0", outside_hours="48"),
            step("RST-3", "RTG-1", 30, "60"),
        ],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09", completed_steps=["RST-1"])],
    )
    assert _numbers(answer) == []
    assert [(n.step, n.reason) for n in answer.not_ready] == [("RST-3", "waits for step RST-2")]


def test_standard_queue_time_does_not_keep_a_step_out_of_the_list() -> None:
    # The job is in the queue now; the standard wait is not a reason to hide it.
    answer = _queue(
        routing_steps=[step("RST-1", "RTG-1", 10, "60", queue_minutes="480")],
        work_orders=[order("WO-1", "RTG-1", "2026-01-09")],
    )
    assert _numbers(answer) == ["WO-1"]


def test_running_and_held_work_is_named_and_not_ranked() -> None:
    held = {"hold": True}
    jobs = single_step_orders(
        ("WO-1", "60", "2026-01-09"), ("WO-2", "60", "2026-01-09"), ("WO-3", "60", "2026-01-09")
    )
    jobs["work_orders"][0]["running"] = ["RST-WO-1"]
    jobs["work_orders"][1]["fields"] = held
    answer = _queue(**jobs)
    assert _numbers(answer) == ["WO-3"]
    assert [(n.order, n.reason) for n in answer.not_ready] == [
        ("WO-1", "is running"),
        ("WO-2", "work order is on hold"),
    ]


def test_a_step_waits_for_its_material() -> None:
    # 5 needed, none in stock, 5 promised for Wednesday.
    lineage = {"table": "Buy", "key": ["PO-1", "1"]}
    need = {"item_id": "part", "qty_required": 5, "qty_issued": 0, "lineage": lineage}
    bought = {
        "order_type": "PO", "order_nbr": "PO-1", "line_nbr": "1", "vendor_id": "V-1",
        "item_id": "part", "qty_ordered": 5, "qty_received": 0, "status": "open",
        "promised_date": "2026-01-07", "receipts": [], "lineage": lineage,
    }  # fmt: skip
    jobs = single_step_orders(("WO-1", "60", "2026-01-09"), fields={"materials": [need]})
    shop = snapshot_of(shop_rows(**jobs), purchase_lines=[bought])
    answer = sequence(shop, "WC-1")
    assert answer.rows == ()
    assert [(n.order, n.reason) for n in answer.not_ready] == [
        ("WO-1", "waits for material until 2026-01-07T00:00:00+00:00")
    ]


def test_hours_are_those_of_the_fastest_machine_at_the_center() -> None:
    # 2 h of standard work: 4 h at 50 percent, 2 h at 100 percent.
    jobs = single_step_orders(("WO-1", "120", "2026-01-09"))
    answer = _queue(work_centers=[center(efficiencies=["50", "100"])], **jobs)
    assert answer.rows[0].hours == "2.0000"


def test_an_empty_queue_is_an_answer() -> None:
    answer = _queue(work_centers=[center(), center("WC-2")], work_orders=[])
    assert (answer.rows, answer.not_ready) == ((), ())


def test_no_float_leaves_in_the_json() -> None:
    def refuse(text: str) -> None:
        raise AssertionError(f"float {text} in the answer")

    json.loads(_queue("critical_ratio").model_dump_json(), parse_float=refuse)


def test_the_run_id_follows_the_inputs() -> None:
    shop = snapshot_of(_rows(work_centers=[center(), center("WC-2")]))
    base = sequence(shop, "WC-1", "edd").source.run_id
    assert sequence(shop, "WC-1", "edd").source.run_id == base
    others = [
        sequence(shop, "WC-1", "spt"),
        sequence(shop, "WC-2", "edd"),
        sequence(shop, "WC-1", "edd", policy="due_date_basic"),
        sequence(snapshot_of(_rows()), "WC-1", "edd"),
    ]
    assert len({base, *(answer.source.run_id for answer in others)}) == 5
