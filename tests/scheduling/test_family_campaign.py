"""`Problem.max_family_campaign`: a limit on operations in a row of one setup family.

After N operations of one setup family in a row on a machine, the next one is from another
family when one could start there at that decision point; otherwise the campaign goes on.
Solvers that do not honor the limit refuse it by name (`unsupported_feature`).

Hand case, one machine, edd, every run 1 s: A1..A5 due 1..5, B1 due 10, B2 due 11.
No limit: A1 A2 A3 A4 A5 B1 B2. Limit 2: A1 A2 | B1 | A3 A4 | B2 | A5.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from kernel_cases import machine, op, request_from
from pydantic import ValidationError

from twinflow.scheduling import registry, solve_portfolio
from twinflow.scheduling.kernel.dispatch import DispatchEngine, gt_branch
from twinflow.scheduling.kernel.index import ProblemIndex
from twinflow.scheduling.model import Problem, SolveRequest, SolveResult
from twinflow.scheduling.seam import Feature
from twinflow.scheduling.solver import solve

HONORS = (
    "atc", "atcs", "backward_load", "beam", "cr", "edd", "fifo", "gt_active", "lfj", "lpt",
    "ms", "spt", "sqno", "sst", "wspt",
)  # fmt: skip
REFUSES = (
    "baseline", "five_phase", "forward_load", "ortools", "reschedule", "rolling_horizon", "rush_insert",
    "sa", "sb_makespan", "sb_wt", "tabu",
)  # fmt: skip


def _job(op_id: str, due: float, family: str | None = None, **fields: Any) -> dict[str, Any]:
    release = fields.pop("release", 0.0)
    run = fields.pop("run", 1.0)
    options = fields.pop("options", None) or {"M": run}
    operation = op(op_id, options, setup_family=family, **fields)
    return {"id": f"J-{op_id}", "due": due, "release": release, "operations": [operation]}


def _request(
    jobs: Sequence[dict[str, Any]], limit: int | None, profile: Any = None, **problem: Any
) -> SolveRequest:
    data = {
        "id": "campaign",
        "jobs": list(jobs),
        "machines": [machine("M")],
        "work_centers": [{"id": "WC"}],
        "max_family_campaign": limit,
    }
    return request_from(data | problem, profile=profile)


def _hand_jobs() -> list[dict[str, Any]]:
    return [
        *(_job(f"A{k}", float(k), "A") for k in range(1, 6)),
        _job("B1", 10.0, "B"),
        _job("B2", 11.0, "B"),
    ]


def _solve(request: SolveRequest, name: str = "edd") -> SolveResult:
    result = solve(request, solver=registry.get(name))
    assert result.verified, result.issues
    return result


def _order(result: SolveResult, machine_id: str = "M") -> list[str]:
    placed = [a for a in result.schedule.assignments if a.machine_id == machine_id]
    return [a.operation_id for a in sorted(placed, key=lambda a: a.start)]


def _starts(result: SolveResult) -> dict[str, float]:
    return {a.operation_id: a.start for a in result.schedule.assignments}


# --- the field and the feature ---------------------------------------------------------------


def test_limit_defaults_to_none_and_must_be_one_or_more() -> None:
    assert _request(_hand_jobs(), None).problem.max_family_campaign is None
    with pytest.raises(ValidationError):
        _request(_hand_jobs(), 0)


def test_a_solver_must_opt_in() -> None:
    assert {i.name for i in registry.available() if registry.honors_family_campaign(i.name)} == set(
        HONORS
    )


def test_a_solver_without_the_flag_is_never_called() -> None:
    calls: list[Problem] = []

    class Silent:
        name = "silent"
        capabilities = frozenset(Feature)

        def solve(self, problem: Problem, **_: Any) -> Any:
            calls.append(problem)
            raise AssertionError("must not run")

    result = solve(_request(_hand_jobs(), 2), solver=Silent())
    assert calls == []
    (issue,) = result.issues
    assert issue.code == "unsupported_feature"
    assert issue.message == "solver silent does not honor max_family_campaign"


# --- the rule by hand ------------------------------------------------------------------------


def test_limit_changes_the_order_by_hand() -> None:
    assert _order(_solve(_request(_hand_jobs(), None))) == "A1 A2 A3 A4 A5 B1 B2".split()
    assert _order(_solve(_request(_hand_jobs(), 2))) == "A1 A2 B1 A3 A4 B2 A5".split()


def test_campaign_goes_on_when_no_other_family_is_ready() -> None:
    # B1 arrives at 3: at t = 2 only A can start, so A3 runs; B1 breaks the campaign at 3.
    jobs = [*(_job(f"A{k}", float(k), "A") for k in range(1, 5)), _job("B1", 10.0, "B", release=3)]
    result = _solve(_request(jobs, 2))
    assert _order(result) == "A1 A2 A3 B1 A4".split()
    assert _starts(result)["A3"] == 2.0


def test_campaign_goes_on_when_the_other_family_must_wait_for_the_next_shift() -> None:
    # Shift [0, 4]: B1 (3 s) no longer fits at t = 2 and would idle the machine until 10.
    jobs = [*(_job(f"A{k}", float(k), "A") for k in range(1, 5)), _job("B1", 20.0, "B", run=3.0)]
    result = _solve(
        _request(
            jobs,
            2,
            machines=[machine("M", calendar_id="C")],
            calendars=[{"id": "C", "intervals": [(0.0, 4.0), (10.0, 20.0)]}],
        )
    )
    assert _order(result) == "A1 A2 A3 A4 B1".split()
    assert _starts(result)["A4"] == 3.0


def test_operations_without_a_family_never_count() -> None:
    jobs = [*(_job(f"N{k}", float(k)) for k in range(1, 4)), _job("B1", 10.0, "B")]
    assert _order(_solve(_request(jobs, 1))) == "N1 N2 N3 B1".split()


def test_an_operation_in_progress_counts_as_the_first_of_the_campaign() -> None:
    running = {"state": "in_progress", "machine_id": "M", "remaining_seconds": 1.0}
    jobs = [
        _job("A0", 0.0, "A", status=running),
        _job("A1", 1.0, "A"),
        _job("A2", 2.0, "A"),
        _job("B1", 10.0, "B"),
    ]
    assert _order(_solve(_request(jobs, 2))) == "A0 A1 B1 A2".split()


def test_the_count_is_per_machine() -> None:
    # A1, A2 on M and A3, A4 on M2: neither machine reaches three in a row before its B.
    jobs = [
        _job("A1", 1.0, "A"),
        _job("A2", 2.0, "A"),
        _job("A3", 1.0, "A", options={"M2": 1.0}),
        _job("A4", 2.0, "A", options={"M2": 1.0}),
        _job("B1", 10.0, "B"),
    ]
    result = _solve(_request(jobs, 2, machines=[machine("M"), machine("M2")]))
    assert _order(result, "M") == "A1 A2 B1".split()
    assert _order(result, "M2") == "A3 A4".split()


def test_macro_job_followers_do_not_run_past_the_limit() -> None:
    # atcs groups A1..A4 (zero setup, close dues) and runs a group as one chain.
    jobs = [*(_job(f"A{k}", 5.0, "A") for k in range(1, 5)), _job("B1", 50.0, "B")]
    profile = {"method_params": {"atcs": {"macro_jobs": True, "merge_window": 10.0}}}
    assert _order(_solve(_request(jobs, None, profile), "atcs")) == "A1 A2 A3 A4 B1".split()
    assert _order(_solve(_request(jobs, 2, profile), "atcs")) == "A1 A2 B1 A3 A4".split()


def test_giffler_thompson_branch_offers_only_the_other_family_at_the_limit() -> None:
    problem = _request(_hand_jobs(), 2).problem
    state = DispatchEngine(ProblemIndex.build(problem), registry.rule("edd")).initial_state()
    assert state.commit("A1", "M") is None
    assert state.commit("A2", "M") is None
    assert gt_branch(state) == (("B1", "M"), ("B2", "M"))


# --- every solver ----------------------------------------------------------------------------


def _longest_avoidable_run(problem: Problem, order: Sequence[str]) -> int:
    """Longest same-family run that went on while another family still waited (all ready at 0)."""
    family = {o.id: o.setup_family for job in problem.jobs for o in job.operations}
    longest = run = 0
    for k, op_id in enumerate(order):
        run = run + 1 if k and family[order[k - 1]] == family[op_id] else 1
        if any(family[later] != family[op_id] for later in order[k:]):
            longest = max(longest, run)
    return longest


@pytest.mark.parametrize("name", HONORS)
def test_honoring_solver_keeps_the_limit(name: str) -> None:
    request = _request(_hand_jobs(), 2)
    assert _longest_avoidable_run(request.problem, _order(_solve(request, name))) <= 2


@pytest.mark.parametrize("name", REFUSES)
def test_other_solver_refuses_the_limit_by_name(name: str) -> None:
    if name == "ortools":
        pytest.importorskip("ortools")
    result = solve(_request(_hand_jobs(), 2), solver=registry.get(name))
    assert result.schedule.status == "UNKNOWN"
    assert [i.code for i in result.issues] == ["unsupported_feature"]
    assert "max_family_campaign" in result.issues[0].message
    assert name in result.issues[0].message


def test_pareto_points_are_refused_not_offered() -> None:
    # Pareto search swaps operations after dispatch, so its points may break the limit.
    setups = [
        {
            "id": "S",
            "terms": [],
            "default_seconds": 5.0,
            "family_matrix": [
                {"from_family": f, "to_family": f, "seconds": 0.0} for f in ("A", "B")
            ],
        }
    ]
    fields = {"machines": [machine("M", setup_function_id="S")], "setup_functions": setups}
    # spt ties go by id: A1 A2 B1. Swapping A2 and B1 trades one more setup for less lateness.
    jobs = [_job("A1", 50.0, "A"), _job("A2", 50.0, "A"), _job("B1", 1.0, "B")]
    free = solve_portfolio(_request(jobs, None, **fields), pipelines=("spt",))
    limited = solve_portfolio(_request(jobs, 2, **fields), pipelines=("spt",))
    assert any(c.id.startswith("pareto:") and c.verified for c in free.candidates)
    points = [c for c in limited.candidates if c.id.startswith("pareto:")]
    assert points
    assert all(not c.verified for c in points)
    assert {i.code for c in points for i in c.issues} == {"unsupported_feature"}
    assert limited.recommended == "00:spt"


def test_default_is_left_out_of_a_dump_so_stored_digests_hold() -> None:
    assert "max_family_campaign" not in _request(_hand_jobs(), None).problem.model_dump()
    limited = _request(_hand_jobs(), 2)
    assert limited.problem.model_dump()["max_family_campaign"] == 2
    assert SolveRequest.model_validate_json(limited.model_dump_json()) == limited
