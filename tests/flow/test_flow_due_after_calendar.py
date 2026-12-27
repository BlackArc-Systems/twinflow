"""A due date after the calendars end: the refusal names a setting only when one helps.

Plans start on Monday 2026-01-05 at 08:00, and calendars run 4 x horizon.days, 730 at most.
"""

from __future__ import annotations

import pytest
from _rows_shop import planned, policy, shop_rows, single_step_orders, snapshot_of

from twinflow.flow import plan


def _message(due: str, **horizon: object) -> str:
    shop = shop_rows(**single_step_orders(("WO-1", "60", due)))
    answer = plan(snapshot_of(shop), policy(backward=True, horizon=horizon))
    (found,) = [issue for issue in answer.issues if issue.code == "due_after_calendar"]
    assert "WO-1" in found.message and due in found.message
    return found.message


@pytest.mark.parametrize(
    ("due", "horizon", "needed"),
    [
        ("2026-03-02", {"days": 14}, 15),  # 57 days / 4
        ("2028-01-04", {}, 183),  # 730 days / 4, the last day that fits
        ("2026-03-02", {"days": 14, "hard": True}, 57),
    ],
)
def test_the_refusal_names_the_horizon_that_reaches_the_due_date(
    due: str, horizon: dict[str, object], needed: int
) -> None:
    assert f"horizon.days = {needed} " in f"{_message(due, **horizon)} "
    shop = shop_rows(**single_step_orders(("WO-1", "60", due)))
    assert planned(shop, policy(backward=True, horizon={**horizon, "days": needed})).rows


@pytest.mark.parametrize(
    ("due", "horizon", "limit"),
    [
        ("2028-01-05", {}, 730),
        ("2036-01-09", {}, 730),
        ("2027-06-01", {"hard": True}, 366),
    ],
)
def test_past_the_limit_the_refusal_names_no_setting(
    due: str, horizon: dict[str, object], limit: int
) -> None:
    message = _message(due, **horizon)
    assert f"{limit} day limit" in message
    assert "horizon." not in message
