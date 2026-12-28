"""Generate content checks for an ERP portfolio's persisted decision evidence."""

from __future__ import annotations

import hashlib
import json
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from twinflow import __version__
from twinflow.application._planning_models import CandidateEvidence, PortfolioEvidence
from twinflow.application._planning_records import StoredProblem
from twinflow.erp.schema import ErpSnapshot


def engine_versions() -> dict[str, str | None]:
    try:
        ortools_version = version("ortools")
    except PackageNotFoundError:
        ortools_version = None
    return {"twinflow_version": __version__, "ortools_version": ortools_version}


def content_digest(body: Any) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def candidate_evidence(plan: dict[str, Any]) -> CandidateEvidence:
    schedule = {key: value for key, value in plan["schedule"].items() if key != "elapsed_seconds"}
    decision = {
        key: plan[key]
        for key in (
            "pipeline",
            "assignments",
            "overtime_seconds",
            "objective_values",
            "issues",
            "problem_digest",
            "snapshot_digest",
            "objective_spec",
        )
    }
    return CandidateEvidence(
        plan_id=plan["id"],
        candidate_id=plan["candidate_id"],
        verified=plan["verified"],
        digest=content_digest({**decision, "schedule": schedule, "verified": plan["verified"]}),
    )


def outcome_digest(portfolio: dict[str, Any], candidates: tuple[CandidateEvidence, ...]) -> str:
    return content_digest(
        {
            "candidates": [(candidate.candidate_id, candidate.digest) for candidate in candidates],
            "issues": portfolio["issues"],
            "menu": portfolio["menu"],
            "recommended": portfolio["recommended"],
        }
    )


def portfolio_evidence(
    problem: StoredProblem,
    snapshot: ErpSnapshot,
    portfolio: dict[str, Any],
    candidates: tuple[CandidateEvidence, ...],
) -> PortfolioEvidence:
    request = problem.request.model_dump(mode="json")
    return PortfolioEvidence.model_validate(
        {
            "portfolio_id": portfolio["id"],
            "problem_id": problem.problem_id,
            "problem_digest": problem.problem_digest,
            "snapshot_digest": problem.snapshot_digest,
            "snapshot_schema": snapshot.schema_version,
            "source": snapshot.source,
            "as_of": snapshot.as_of,
            "plant_timezone": snapshot.plant_timezone,
            "profile_digest": portfolio["profile_digest"],
            "profile_sequence": portfolio["profile_sequence"],
            "profile_signed": portfolio["profile_signed"],
            "k_table_digest": portfolio["k_table_digest"],
            "k_table_sequence": portfolio["k_table_sequence"],
            "builder_version": problem.builder_version,
            **portfolio["engine_versions"],
            "calendars_digest": content_digest(request["problem"]["calendars"]),
            "objective": request["profile"]["objective"],
            "overrides": request["overrides"],
            "seed": portfolio["seed"],
            "budget_seconds": portfolio["budget_seconds"],
            "pipelines": portfolio["pipelines"],
            "candidates": candidates,
            "outcome_digest": outcome_digest(portfolio, candidates),
            "replay_of": portfolio.get("replay_of"),
        }
    )
