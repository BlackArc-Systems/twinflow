"""Plain sentences about a plan: why an order is late, why one step ran before another."""

from __future__ import annotations

from typing import Any

from _flow_shop import daily_hours, order, snapshot, step, three_orders

from twinflow.flow.answers import PlanAnswer, StepRef
from twinflow.flow.explain import explain_late, why_this_order
from twinflow.flow.plan import plan
from twinflow.flow.policy import policy_ref, resolve

EDD: dict[str, Any] = {"id": "shop", "version": 3, "solvers": {"daily": ["edd"]}}
SOURCE_LINE = f"Policy shop, version 3, digest {policy_ref(resolve(EDD)).digest[:12]}."


def _codes(explanation: Any) -> list[str]:
    assert (explanation.status, explanation.sentences) == ("refused", ())
    return [issue.code for issue in explanation.issues]


def test_why_an_order_is_late_names_the_order_that_held_the_machine() -> None:
    # WO-1 runs noon to 20:00, WO-2 20:00 to 02:00, 2 h after its due day ended
    shop = snapshot(
        order("WO-1", "2026-10-05", step("10", 8)), order("WO-2", "2026-10-05", step("10", 6))
    )
    answer = plan(shop, EDD)
    assert explain_late(answer, "WO-2", EDD).sentences == (
        "WO-2 is due 2026-10-06T00:00:00+00:00 and finishes 2026-10-06T02:00:00+00:00, "
        "2.00 hours late.",
        "Step 10 of WO-2 waited 8.00 hours for PRESS-1, which ran step 10 of WO-1.",
        "The plan was made by daily/edd.",
        SOURCE_LINE,
    )


def test_an_order_on_time_says_so() -> None:
    first, *_ = explain_late(plan(three_orders(), EDD), "WO-1", EDD).sentences
    assert first == (
        "WO-1 is not late: it is due 2026-10-08T00:00:00+00:00 "
        "and finishes 2026-10-06T06:00:00+00:00."
    )


def test_waits_for_a_closed_machine_and_an_earlier_step_are_named() -> None:
    first = step("10", 2, move_seconds=3600.0)
    shop = snapshot(
        order("WO-1", "2026-10-05", first, step("20", 2, "PACK")),
        machines={"PRESS-1": "PRESS", "PACK-1": "PACK"},
        calendar=daily_hours(13, 17),
    )
    sentences = explain_late(plan(shop, EDD), "WO-1", EDD).sentences
    assert (
        "Step 20 of WO-1 waited 1.00 hours after step 10 of WO-1 finished, "
        "for move, queue or outside time." in sentences
    )
    assert "Step 10 of WO-1 waited 1.00 hours for PRESS-1 to open." in sentences


def test_why_this_order_gives_the_rule_and_the_facts() -> None:
    answer = plan(three_orders(), EDD)
    asked = StepRef(order="WO-2", step="10"), StepRef(order="WO-3", step="10")
    assert why_this_order(answer, *asked, EDD).sentences == (
        "On PRESS-1, step 10 of WO-3 starts 2026-10-05T12:00:00+00:00 and "
        "step 10 of WO-2 starts 2026-10-05T18:00:00+00:00.",
        "Step 10 of WO-2 could also have started first, so the order was a choice.",
        "Step 10 of WO-3: due 2026-10-06T00:00:00+00:00, weight 1.000, setup 0.00 hours, "
        "run 6.00 hours.",
        "Step 10 of WO-2: due 2026-10-07T00:00:00+00:00, weight 1.000, setup 0.00 hours, "
        "run 8.00 hours.",
        "The choice was made by daily/edd, set in solvers.daily. "
        "Equal priorities go by solvers.tie_break = op_id.",
        SOURCE_LINE,
    )


def test_why_this_order_says_when_the_second_step_was_not_ready() -> None:
    shop = snapshot(
        order("WO-1", "2026-10-09", step("10", 4)),
        order("WO-2", "2026-10-05", step("10", 1, queue_seconds=7200.0)),
    )
    asked = StepRef(order="WO-1", step="10"), StepRef(order="WO-2", step="10")
    sentences = why_this_order(plan(shop, EDD), *asked, EDD).sentences
    assert sentences[1] == (
        "Step 10 of WO-2 could not start before 2026-10-05T14:00:00+00:00, "
        "so it could not go first."
    )


def test_a_plan_made_under_another_policy_is_not_explained() -> None:
    answer = plan(three_orders(), EDD)
    other = {**EDD, "version": 4}
    asked = StepRef(order="WO-2", step="10"), StepRef(order="WO-3", step="10")
    assert _codes(explain_late(answer, "WO-2", other)) == ["policy_mismatch"]
    assert _codes(why_this_order(answer, *asked, other)) == ["policy_mismatch"]


def test_a_stored_plan_needs_its_evidence_back() -> None:
    answer = plan(three_orders(), EDD)
    stored = PlanAnswer.model_validate_json(answer.model_dump_json())
    assert _codes(explain_late(stored, "WO-2", EDD)) == ["evidence_missing"]
    restored = stored.model_copy(update={"evidence": answer.evidence})
    assert explain_late(restored, "WO-2", EDD).status == "explained"


def test_questions_the_plan_cannot_answer_are_refused_by_name() -> None:
    shop = snapshot(
        order("WO-1", "2026-10-09", step("10", 4), step("20", 1, "PACK")),
        machines={"PRESS-1": "PRESS", "PACK-1": "PACK"},
    )
    answer = plan(shop, EDD)
    press, pack = StepRef(order="WO-1", step="10"), StepRef(order="WO-1", step="20")
    assert _codes(explain_late(answer, "WO-7", EDD)) == ["order_not_in_plan"]
    unknown = StepRef(order="WO-7", step="10")
    assert _codes(why_this_order(answer, press, unknown, EDD)) == ["step_not_in_plan"]
    assert _codes(why_this_order(answer, press, pack, EDD)) == ["different_machines"]
    assert _codes(why_this_order(answer, press, press, EDD)) == ["same_step"]
