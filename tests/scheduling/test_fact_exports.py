"""The facade offers what the policy layer reads: measures, facts, settings types, flags."""

from __future__ import annotations

import pytest

import twinflow.scheduling as facade
from twinflow.scheduling import drum, explain, model, registry, stability
from twinflow.scheduling.learning import ktable

EXPORTS = {
    drum: ("DRUM_SHARE", "solve_with_drum"),
    stability: ("churn_percent",),
    explain: (
        "JobLateness", "JobLink", "LateFacts", "OperationFacts", "OrderFacts", "Wait",
        "WaitCause",
        "late_facts", "late_jobs", "order_facts",
    ),
    model: ("Id", "LoadWeights", "MenuAxes", "MethodParams", "Pipeline", "WeightClass"),
    ktable: ("KTable", "as_k_lookup"),
}  # fmt: skip


@pytest.mark.parametrize(
    ("module", "name"), [(module, name) for module, names in EXPORTS.items() for name in names]
)
def test_facade_exports(module: object, name: str) -> None:
    assert name in facade.__all__
    assert getattr(facade, name) is getattr(module, name)


def test_facade_answers_solver_flags_by_name() -> None:
    assert facade.solver_honors_family_campaign is registry.honors_family_campaign
    assert facade.solver_accepts_tie_break is registry.accepts_tie_break
    assert facade.solver_honors_family_campaign("edd") is True
    assert facade.solver_honors_family_campaign("baseline") is False
    assert facade.solver_accepts_tie_break("tabu") is False
