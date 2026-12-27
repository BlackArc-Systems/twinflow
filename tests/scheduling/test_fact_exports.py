"""The facade offers the measures and facts the policy layer reads."""

from __future__ import annotations

import pytest

import twinflow.scheduling as facade
from twinflow.scheduling import explain, stability


@pytest.mark.parametrize(
    ("module", "name"),
    [(stability, "churn_percent"), (explain, "late_facts"), (explain, "order_facts")],
)
def test_facade_exports(module: object, name: str) -> None:
    assert name in facade.__all__
    assert getattr(facade, name) is getattr(module, name)
