"""A backward plan reads `solvers.id_order` itself, so the daily solver need not."""

from __future__ import annotations

from _rows_shop import planned, policy, shop_rows, single_step_orders


def test_baseline_with_backward_loading_reads_order_numbers_as_numbers() -> None:
    shop = shop_rows(
        **single_step_orders(("WO-10", "60", "2026-01-09"), ("WO-9", "60", "2026-01-09"))
    )
    chosen = policy("baseline", backward=True, solvers={"id_order": "number"})
    answer = planned(shop, chosen)
    assert answer.source.method == "daily/latest_finish"
    assert [row.order for row in sorted(answer.rows, key=lambda row: row.start)] == [
        "WO-9",
        "WO-10",
    ]
