"""`solve_with_drum`: schedule the declared center first, hold it, then plan the rest.

Hand case. Drum machine D1, finish machine F1. X: drum 5, due 12. Y: drum 5, then finish 10,
due 16. edd alone runs X first: Y ends 5 + 5 + 10 = 20, 4 late. The drum step sees Y's tail of
10 (slack 16 - 15 = 1 against 12 - 5 = 7), so Y goes first: Y ends 15, X ends 10, nothing late.
"""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from typing import Any

import pytest
from generators import random_request
from kernel_cases import machine, op, request_from

import twinflow.scheduling as facade
import twinflow.scheduling.drum as drum_module
from twinflow.scheduling import solve_portfolio
from twinflow.scheduling.drum import solve_with_drum
from twinflow.scheduling.model import Candidate, ObjectiveKind, PortfolioResult, SolveRequest
from twinflow.scheduling.overrides import apply_overrides
from twinflow.scheduling.verifier import verify

TARDINESS = {"mode": "lexicographic", "levels": [{"kind": "weighted_tardiness"}]}
PROPERTY_SEEDS = range(40)
MIN_PROPERTY_PLANS = 25
SEED_WITHOUT_THE_ORDER = 440
"""A maximum lag that no plan meets behind the job before it at the drum."""


def _drum(op_id: str, run: float = 5.0, **fields: Any) -> dict[str, Any]:
    return op(op_id, {"D1": run}, center="D", **fields)


def _rest(op_id: str, run: float, **fields: Any) -> dict[str, Any]:
    return op(op_id, {"F1": run}, center="F", **fields)


def _job(job_id: str, due: float | None, *ops: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"id": job_id, "due": due, "operations": list(ops)} | fields


def _request(
    jobs: Sequence[dict[str, Any]],
    overrides: Sequence[dict[str, Any]] = (),
    profile: dict[str, Any] | None = None,
    **problem: Any,
) -> SolveRequest:
    data = {
        "id": "drum",
        "jobs": list(jobs),
        "machines": [machine("D1", center="D"), machine("F1", center="F")],
        "work_centers": [{"id": "D"}, {"id": "F"}, {"id": "EMPTY"}],
    }
    return request_from(
        data | problem, profile={"objective": TARDINESS} | (profile or {}), overrides=overrides
    )


def _hand_request(**fields: Any) -> SolveRequest:
    return _request(
        [
            _job("X", 12.0, _drum("X-1")),
            _job("Y", 16.0, _drum("Y-1"), _rest("Y-2", 10.0, after=["Y-1"])),
        ],
        **fields,
    )


def _run(request: SolveRequest, drum: str = "ms", rest: str = "edd", **kw: Any) -> PortfolioResult:
    return solve_with_drum(request, "D", drum_pipelines=(drum,), rest_pipelines=(rest,), **kw)


def _recommended(result: PortfolioResult) -> Candidate:
    assert result.recommended is not None, (result.issues, [c.issues for c in result.candidates])
    return next(c for c in result.candidates if c.id == result.recommended)


def _starts(result: PortfolioResult) -> dict[str, float]:
    return {a.operation_id: a.start for a in _recommended(result).schedule.assignments}


def _tardiness(result: PortfolioResult) -> float:
    return _recommended(result).objective_values[ObjectiveKind.WEIGHTED_TARDINESS]


# --- by hand ---------------------------------------------------------------------------------


def _edd_plan(result: PortfolioResult) -> tuple[dict[str, float], float]:
    """Starts and weighted tardiness of the edd candidate (a Pareto point may beat it)."""
    edd = next(c for c in result.candidates if c.id == "00:edd")
    starts = {a.operation_id: a.start for a in edd.schedule.assignments}
    return starts, edd.objective_values[ObjectiveKind.WEIGHTED_TARDINESS]


def test_the_drum_step_changes_the_plan_by_hand() -> None:
    alone = solve_portfolio(_hand_request(), pipelines=("edd",))
    assert _edd_plan(alone) == ({"X-1": 0.0, "Y-1": 5.0, "Y-2": 10.0}, 4.0)
    assert _edd_plan(_run(_hand_request())) == ({"Y-1": 0.0, "X-1": 5.0, "Y-2": 5.0}, 0.0)


def test_heads_come_from_the_route_before_the_drum() -> None:
    # X (due first) needs 8 s of preparation, so the drum gives [0, 5] to Y, X starts at 8.
    request = _request(
        [
            _job("X", 14.0, _rest("X-1", 8.0), _drum("X-2", after=["X-1"])),
            _job("Y", 30.0, _drum("Y-1")),
        ]
    )
    assert _starts(_run(request, "edd")) == {"X-1": 0.0, "X-2": 8.0, "Y-1": 0.0}


def test_a_route_that_returns_to_the_drum_keeps_the_time_between() -> None:
    request = _request(
        [
            _job(
                "X",
                20.0,
                _drum("X-1"),
                _rest("X-2", 4.0, after=["X-1"]),
                _drum("X-3", after=["X-2"]),
            )
        ]
    )
    assert _starts(_run(request)) == {"X-1": 0.0, "X-2": 5.0, "X-3": 9.0}


def test_the_due_date_of_an_assembly_reaches_its_components() -> None:
    # C has no due date; the assembly A it feeds is due 15 and takes 10, so C goes before X.
    request = _request(
        [
            _job("X", 12.0, _drum("X-1")),
            _job("C", None, _drum("C-1")),
            _job("A", 15.0, _rest("A-1", 10.0, after=["C-1"])),
        ]
    )
    pytest.importorskip("ortools")
    result = _run(request, "ortools", budget_seconds=5.0)
    assert _starts(result) == {"C-1": 0.0, "X-1": 5.0, "A-1": 5.0}


def test_work_in_progress_and_pins_on_the_drum_stay() -> None:
    running = {"state": "in_progress", "machine_id": "D1", "remaining_seconds": 3.0}
    request = _request(
        [
            _job("X", 12.0, _drum("X-1", status=running)),
            _job("Y", 90.0, _drum("Y-1", pin={"earliest_start": 20.0, "latest_start": 20.0})),
            _job("Z", 50.0, _drum("Z-1"), _rest("Z-2", 1.0, after=["Z-1"])),
        ]
    )
    assert _starts(_run(request)) == {"X-1": 0.0, "Y-1": 20.0, "Z-1": 3.0, "Z-2": 8.0}


def test_overrides_are_applied_once_and_the_original_request_is_checked() -> None:
    overrides = [
        {
            "id": "s", "kind": "split", "hardness": "hard", "job_id": "Y",
            "fractions": [0.5, 0.5], "fact_ref": "f", "reason": "r",
        },
        {
            "id": "h", "kind": "hold", "hardness": "hard", "job_id": "X", "until": 30.0,
            "fact_ref": "f", "reason": "r",
        },
    ]  # fmt: skip
    request = _hand_request(overrides=overrides)
    result = _run(request)
    assert _starts(result)["X-1"] >= 30.0
    assert {"Y-1~1", "Y-1~2"} < set(_starts(result))
    schedule = _recommended(result).schedule
    assert verify(apply_overrides(request), request.overrides, schedule, None).valid


def test_a_center_without_open_work_plans_the_rest_alone() -> None:
    request = _hand_request()
    result = solve_with_drum(request, "EMPTY", drum_pipelines=("ms",), rest_pipelines=("edd",))
    assert _starts(result) == _starts(solve_portfolio(request, pipelines=("edd",)))


# --- closed hours ----------------------------------------------------------------------------

SHIFTS = [(24.0 * day + 6, 24.0 * day + 14) for day in range(5)]
"""Open 06 to 14 on five days, in hours. Over all days that is 2.6 clock hours for one open one."""


def _shift_request(*jobs: dict[str, Any], now: float = 5.5, **fields: Any) -> SolveRequest:
    return _request(
        jobs,
        now=now,
        machines=[
            machine("D1", center="D", calendar_id="C"),
            machine("F1", center="F", calendar_id="C"),
        ],
        calendars=[{"id": "C", "intervals": SHIFTS}],
        **fields,
    )


def _saw_then_drum(**drum: Any) -> dict[str, Any]:
    first = _rest("X-1", 1.0, shift_crossing="pause")
    return _job("X", 99.0, first, _drum("X-2", 4.0, after=["X-1"], shift_crossing="pause", **drum))


@pytest.mark.parametrize("now", [5.5, 5.75])
def test_the_drum_starts_when_the_step_before_it_really_ends(now: float) -> None:
    # The first step runs 06 to 07 for any `now` before the shift opens.
    assert _starts(_run(_shift_request(_saw_then_drum(), now=now))) == {"X-1": 6.0, "X-2": 7.0}


def test_a_step_before_the_drum_waits_for_the_next_day_when_the_shift_ends() -> None:
    # 1 hour is left on day 0 and the step takes 2: with `pause` it ends on day 1 at 07.
    first = _rest("X-1", 2.0, shift_crossing="pause")
    job = _job("X", 99.0, first, _drum("X-2", 1.0, after=["X-1"]))
    assert _starts(_run(_shift_request(job, now=13.0))) == {"X-1": 13.0, "X-2": 31.0}
    # with `forbid` it starts on day 1 and ends at 08.
    job["operations"][0]["shift_crossing"] = "forbid"
    assert _starts(_run(_shift_request(job, now=13.0))) == {"X-1": 30.0, "X-2": 32.0}


def test_a_step_between_two_visits_to_the_drum_leaves_no_gap_at_the_drum() -> None:
    steps = (
        _drum("X-1", 2.0),
        _rest("X-2", 1.0, after=["X-1"]),
        _drum("X-3", 2.0, after=["X-2"]),
    )
    result = _run(_shift_request(_job("X", 99.0, *steps)))
    assert _starts(result) == {"X-1": 6.0, "X-2": 8.0, "X-3": 9.0}


def test_jobs_that_share_the_machine_before_the_drum_leave_no_gap() -> None:
    """Alone, both reach the drum at 07. B is due first, so it goes first there.

    `baseline` runs A before B on F1, so B is at the drum at 08. With held starts A would keep
    11, B would not fit before it, and the drum would stand idle from 07 to 11.
    """

    def job(number: str, due: float) -> dict[str, Any]:
        first = _rest(f"{number}-1", 1.0)
        return _job(number, due, first, _drum(f"{number}-2", 4.0, after=[f"{number}-1"]))

    request = _request([job("A", 60.0), job("B", 50.0)], now=6.0)
    result = _run(request, "edd", "baseline")
    assert _starts(result) == {"A-1": 6.0, "B-1": 7.0, "B-2": 8.0, "A-2": 12.0}


def test_a_plan_that_cannot_keep_the_order_holds_the_starts_and_says_so() -> None:
    request = random_request(SEED_WITHOUT_THE_ORDER)
    center = request.problem.work_centers[0].id
    result = solve_with_drum(
        request, center, drum_pipelines=("edd",), rest_pipelines=("fifo",), budget_seconds=5.0
    )
    assert _recommended(result).verified
    assert "drum_starts_held" in {issue.code for issue in result.issues}


def test_a_crew_that_starts_later_holds_the_step_before_the_drum() -> None:
    job = _saw_then_drum()
    job["operations"][0]["operator_needs"] = [{"pool_id": "CREW", "quantity": 1, "phase": "both"}]
    crew = {"id": "CREW", "size": 1, "calendar_id": "LATE"}
    calendars = [
        {"id": "C", "intervals": SHIFTS},
        {"id": "LATE", "intervals": [(11.0, 14.0), (30.0, 38.0)]},
    ]
    request = _shift_request(job, _job("Y", 100.0, _drum("Y-1", 2.0, ready_time=9.5)), now=8.0)
    problem = request.problem.model_dump() | {"operator_pools": [crew], "calendars": calendars}
    held = request_from(problem, profile={"objective": TARDINESS})
    # X is due first, but its material is at the drum at 12 only, so Y goes before it.
    assert _starts(_run(held, "edd")) == {"X-1": 11.0, "X-2": 12.0, "Y-1": 9.5}


# --- refusals --------------------------------------------------------------------------------


def _codes(result: PortfolioResult) -> list[str]:
    assert result.recommended is None
    assert result.candidates == ()
    return [i.code for i in result.issues]


def test_unknown_center_is_a_named_issue() -> None:
    result = solve_with_drum(
        _hand_request(), "nope", drum_pipelines=("ms",), rest_pipelines=("edd",)
    )
    assert _codes(result) == ["unknown_drum_center"]
    assert result.issues[0].path == "center_id"


@pytest.mark.parametrize("share", [0.0, 1.0, -1.0, float("nan")])
def test_drum_share_outside_zero_to_one_is_a_named_issue(share: float) -> None:
    assert _codes(_run(_hand_request(), drum_share=share)) == ["drum_share"]


def test_bad_budget_is_a_named_issue() -> None:
    assert _codes(_run(_hand_request(), budget_seconds=0.0)) == ["budget"]


def test_missing_ortools_is_a_named_issue_not_a_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.import_module

    def without_ortools(name: str, package: str | None = None) -> Any:
        if name.startswith("ortools"):
            raise ImportError(name)
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", without_ortools)
    codes = _codes(_run(_hand_request(), "ortools"))
    assert "optional_dependency_missing" in codes
    assert "drum_not_scheduled" in codes


def test_one_missing_solver_among_several_is_still_reported() -> None:
    result = solve_with_drum(
        _hand_request(), "D", drum_pipelines=("nope", "ms"), rest_pipelines=("edd",)
    )
    assert _tardiness(result) == 0.0
    assert [(i.code, i.path) for i in result.issues] == [("unknown_solver", "drum.solver")]


def test_a_drum_solver_that_ignores_the_campaign_limit_is_refused() -> None:
    result = _run(_hand_request(max_family_campaign=1), "tabu")
    assert _codes(result) == ["unsupported_feature", "no_verified_candidate", "drum_not_scheduled"]


@pytest.mark.parametrize(
    ("pipelines", "winner"),
    [(("ms",), "ms"), (("nope", "ms"), "ms"), (("fifo", "ms"), "ms"), (("ms", "fifo"), "ms")],
)
def test_the_result_names_the_drum_pipeline_that_was_used(
    pipelines: tuple[str, ...], winner: str
) -> None:
    # ms finds the plan without tardiness; fifo runs X-1 first and makes Y late.
    result = solve_with_drum(
        _hand_request(), "D", drum_pipelines=pipelines, rest_pipelines=("edd",)
    )
    assert result.drum_pipeline == winner
    assert result.model_dump()["drum_pipeline"] == winner


def test_a_drum_plan_from_a_later_stage_names_every_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    real = drum_module.solve_portfolio

    def last_stage_wins(request: SolveRequest, **kw: Any) -> PortfolioResult:
        result = real(request, **kw)
        chosen = next((c for c in result.candidates if c.pipeline == ("fifo", "tabu")), None)
        return result.model_copy(update={"recommended": chosen.id}) if chosen else result

    monkeypatch.setattr(drum_module, "solve_portfolio", last_stage_wins)
    assert _run(_hand_request(), "fifo->tabu").drum_pipeline == "fifo->tabu"


def test_a_pareto_point_that_wins_the_drum_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    real = drum_module.solve_portfolio

    def pareto_wins(request: SolveRequest, **kw: Any) -> PortfolioResult:
        result = real(request, **kw)
        found = result.candidates[0]
        schedule = found.schedule.model_copy(update={"solver": "pareto_search"})
        point = found.model_copy(update={"id": "pareto:0", "pipeline": (), "schedule": schedule})
        return result.model_copy(update={"candidates": (point,), "recommended": point.id})

    monkeypatch.setattr(drum_module, "solve_portfolio", pareto_wins)
    assert _run(_hand_request()).drum_pipeline == "pareto_search"


def test_no_drum_plan_names_no_pipeline_and_leaves_the_dump_as_it_was() -> None:
    plain = solve_portfolio(_hand_request(), pipelines=("edd",))
    for result in (plain, _run(_hand_request(), "nope")):
        assert result.drum_pipeline is None
        assert "drum_pipeline" not in result.model_dump(mode="json")


# --- any request -----------------------------------------------------------------------------


def test_plans_of_random_requests_hold_on_the_original() -> None:
    planned = 0
    for seed in PROPERTY_SEEDS:
        request = random_request(seed)
        center = request.problem.work_centers[0].id
        result = solve_with_drum(
            request, center, drum_pipelines=("atcs",), rest_pipelines=("fifo",), budget_seconds=5.0
        )
        for candidate in result.candidates:
            if not candidate.verified:
                continue
            planned += 1
            verdict = verify(
                apply_overrides(request),
                request.overrides,
                candidate.schedule.model_copy(update={"primary_value": None}),
                request.previous_plan,
            )
            assert verdict.valid, (seed, verdict.issues)
    assert planned >= MIN_PROPERTY_PLANS


def test_facade_exports_it() -> None:
    assert facade.solve_with_drum is solve_with_drum
    assert "solve_with_drum" in facade.__all__
