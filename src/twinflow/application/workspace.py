"""Agent-first use cases, independent of HTTP and UI state."""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import IO, Any

from twinflow.application import scenarios
from twinflow.application.linear_draft import LinearDraft, compile_draft
from twinflow.application.projects import ProjectError, ProjectLimits, ProjectStore
from twinflow.application.repository import WorkspaceRepository
from twinflow.application.schedule_intake import decode_upload, preview_mapping
from twinflow.application.schedule_problem import (
    build_request,
    record_fields,
)
from twinflow.application.solver_port import MAX_SCHEDULE_SECONDS, build_solver
from twinflow.scheduling import SolveResult, solve

log = logging.getLogger(__name__)
_WORKSPACE_WORKERS = 2
WORKSPACE_JOB_SURFACE = "workspace"


class WorkspaceOwned(RuntimeError):  # noqa: N818 - names the condition, like the message
    """Another process holds the workspace's owner lock."""


@dataclass(frozen=True)
class WorkSubmission:
    key: str
    fingerprint: str
    job: dict[str, Any]
    work: Callable[[str, Callable[[], bool]], dict[str, Any]]


@dataclass
class _ActiveWork:
    queued_at: float
    started_at: float | None = None
    future: Future[None] | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _status_explanation(result: SolveResult, backend: str) -> str:
    """One sentence on what the named registered solver and the verifier concluded."""
    status = result.schedule.status
    if result.verified and status == "OPTIMAL":
        return f"The {backend} solver reported and the verifier checked an optimal assignment"
    if result.verified:
        return f"Verified {backend} schedule"
    if status == "INFEASIBLE":
        return f"The {backend} solver reported infeasibility for the translated finite problem"
    return "No verified feasibility or infeasibility conclusion is available"


def _dispatch_mode(result: dict[str, Any]) -> str:
    """How the experiment released work: per-piece baseline or the scenario's own dispatch."""
    return "piece_dispatch" if "schedule_baseline" in result else "scenario_dispatch"


_COMPARE_INTERPRETATION = (
    "Candidate minus baseline; descriptive simulated differences, not a significance claim."
)


def _utc(moment: str) -> str:
    """An ISO time as the UTC text jobs store, so text order is time order."""
    parsed = datetime.fromisoformat(moment)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _job_labels(scenario: dict[str, Any]) -> dict[str, Any]:
    """What run history filters on, fixed when the job is submitted (T-307)."""
    capsule = scenario["capsule"]
    request = capsule.get("experiment", {}).get("request")
    return {
        "project_id": scenario.get("project_id"),
        "domain": str(capsule["model"].get("domain", "manufacturing")),
        "request": request if isinstance(request, str) else None,
    }


class Workspace:
    """One trusted local workspace with immutable scenarios and bounded experiments."""

    def __init__(
        self,
        root: str | Path,
        examples_root: str | Path = "examples",
        *,
        max_active_jobs: int = 4,
        max_replications: int = 50,
        max_records_per_kind: int = 10_000,
        max_evidence_rows: int = 1_000,
        max_content_bytes: int = 5_242_880,
        deployment_mode: str = "local",
        project_limits: ProjectLimits | None = None,
    ) -> None:
        workspace_root = Path(root).resolve()
        workspace_root.mkdir(parents=True, exist_ok=True)
        self._ownership: IO[bytes] = (workspace_root / ".owner.lock").open("a+b")
        try:
            fcntl.flock(self._ownership.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._ownership.close()
            raise WorkspaceOwned("Workspace is already owned by another service process") from exc
        try:
            self.repository = WorkspaceRepository(
                workspace_root, max_records_per_kind=max_records_per_kind
            )
            self._recovered = self.repository.recover_jobs(_now())
            self.projects = ProjectStore(self.repository, project_limits)
        except BaseException:
            self._ownership.close()
            raise
        self.examples_root = Path(examples_root).resolve()
        self.max_active_jobs = max_active_jobs
        self.max_replications = max_replications
        self.max_records_per_kind = max_records_per_kind
        self.max_evidence_rows = max_evidence_rows
        self.max_content_bytes = max_content_bytes
        self.deployment_mode = deployment_mode
        self._pool = ThreadPoolExecutor(
            max_workers=_WORKSPACE_WORKERS, thread_name_prefix="twinflow-workspace"
        )
        self._lock = threading.Lock()
        self._closed = False
        self._executor_unavailable = False
        self._canceled: set[str] = set()
        self._active: dict[str, _ActiveWork] = {}
        self._unsettled: set[str] = set()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._canceled.update(self._active)
        self._pool.shutdown(wait=True, cancel_futures=False)
        fcntl.flock(self._ownership.fileno(), fcntl.LOCK_UN)
        self._ownership.close()

    def now(self) -> str:
        """Return the service timestamp used for repository audit events."""
        return _now()

    def worker_status(self) -> dict[str, Any]:
        """Report live local worker state independently of persisted job history."""
        with self._lock:
            queued = [item.queued_at for item in self._active.values() if item.started_at is None]
            running = [
                item.started_at for item in self._active.values() if item.started_at is not None
            ]
            now = time.monotonic()
            return {
                "status": "draining"
                if self._closed
                else "degraded"
                if self._executor_unavailable or self._unsettled
                else "ready",
                "capacity": _WORKSPACE_WORKERS,
                "queued": len(queued),
                "running": len(running),
                "oldest_queued_seconds": round(now - min(queued), 3) if queued else None,
                "oldest_running_seconds": round(now - min(running), 3) if running else None,
                "recovered_on_startup": self._recovered,
                "executor_available": not self._executor_unavailable and not self._closed,
                "unsettled": len(self._unsettled),
            }

    def capabilities(self) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "mode": self.deployment_mode,
            "actions": [
                "validate",
                "import",
                "export",
                "branch",
                "evaluate",
                "compare",
                "draft",
                "model_draft_compile",
                "model_draft_import",
                "schedule_upload_preview",
                "schedule_snapshot_commit",
                "schedule_snapshot_solve",
                "schedule_snapshot_baseline",
                "answer",
                "ingest_events",
                "build_snapshot",
                "schedule",
                "query_evidence",
            ],
            "limits": {
                "max_content_bytes": self.max_content_bytes,
                "max_replications": self.max_replications,
                "max_active_jobs": self.max_active_jobs,
                "max_wall_seconds": 120,
            },
            "supported_profiles": [
                "manufacturing.basic",
                "office.basic",
                "process.basic",
                "supply_chain.basic",
            ],
            "agent_workflow": [
                "discover schema",
                "collect facts",
                "resolve questions",
                "validate",
                "import",
                "branch",
                "evaluate",
                "compare",
                "export",
            ],
            "production_writeback": False,
        }

    def examples(self) -> list[dict[str, str]]:
        legacy = [
            {
                "id": p.parent.name,
                "name": p.parent.name.replace("-", " ").title(),
                "domain": "manufacturing",
            }
            for p in sorted(self.examples_root.glob("*/model.yaml"))
            if (p.parent / "plan.csv").is_file()
        ]
        capsules = [
            {
                "id": "capsule-" + p.name.removesuffix(".twin.yaml"),
                "name": p.name.removesuffix(".twin.yaml").replace("-", " ").title(),
                "domain": "supply_chain" if p.name.startswith("supply-") else "office",
            }
            for p in sorted((self.examples_root / "capsules").glob("*.twin.yaml"))
            if p.name != "spring.twin.yaml"
        ]
        return legacy + capsules

    def load_example(self, name: str) -> dict[str, Any]:
        example = next((e for e in self.examples() if e["id"] == name), None)
        if example is None:
            raise KeyError(name)
        if name.startswith("capsule-"):
            path = self.examples_root / "capsules" / (name.removeprefix("capsule-") + ".twin.yaml")
            return self.import_scenario(path.read_text(encoding="utf-8"), example["name"])
        capsule = scenarios.example_capsule(
            self.examples_root / name / "model.yaml", self.examples_root / name / "plan.csv"
        )
        return self.import_scenario(json.dumps(capsule.to_dict()), example["name"])

    def import_scenario(
        self,
        content: str,
        name: str,
        parent_id: str | None = None,
        draft_link: dict[str, Any] | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        if self.repository.count("scenarios") >= self.max_records_per_kind:
            raise ValueError("Scenario quota reached")
        capsule = scenarios.validate_content(content)
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "name": name.strip() or "Untitled scenario",
            "digest": capsule.digest,
            "parent_id": parent_id,
            "project_id": project_id,
            "created_at": _now(),
            "capsule": capsule.to_dict(),
            "summary": scenarios.describe(capsule),
            "validity": "provisional",
        }
        if draft_link is not None:
            record["draft_link"] = draft_link
        self.repository.create("scenarios", record["id"], record)
        self.repository.append_audit(_now(), "import", "scenario", record["id"], "created")
        return record

    def import_project(
        self, project_id: str, file: str | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """Import a project's scenario capsule with its tables read from the project folder.

        `file` names the `*.twin.yaml`; without it the project must hold exactly one.
        KeyError when the project or the named file is missing; ValueError when the
        capsule is not valid.
        """
        if file is None:
            choices = self.projects.capsules(project_id)
            if len(choices) != 1:
                raise ProjectError(
                    "This project has no .twin.yaml scenario file."
                    if not choices
                    else "Name the scenario file to import: " + ", ".join(choices) + "."
                )
            file = choices[0]
        path = self.projects.resolve(project_id, file)
        capsule = scenarios.load_capsule(path, self.projects.limits.max_file_bytes)
        project = self.projects.get(project_id)
        record = self.import_scenario(
            json.dumps(capsule.to_dict(), allow_nan=False),
            name or f"{project['name']} · {file.removesuffix('.twin.yaml')}",
            project_id=project_id,
        )
        self.repository.append_audit(_now(), "project_import", "project", project_id, "imported")
        return record

    def branch(self, scenario_id: str, name: str, content: str) -> dict[str, Any]:
        parent = self.repository.get("scenarios", scenario_id)
        # Explicit edited content is validated. Parent relationship is server-owned.
        child = scenarios.validate_content(content).to_dict()
        child["provenance"]["parent_digest"] = parent["digest"]
        return self.import_scenario(
            json.dumps(child), name, scenario_id, project_id=parent.get("project_id")
        )

    def submit(
        self, scenario_id: str, reps: int, seed: int, key: str, *, correlation_id: str | None = None
    ) -> dict[str, Any]:
        if (
            not 1 <= reps <= self.max_replications
            or not 0 <= seed <= 2**32 - 1
            or not key
            or len(key) > 200
        ):
            raise ValueError("Invalid experiment settings or request key")
        scenario = self.repository.get("scenarios", scenario_id)
        fingerprint = hashlib.sha256(
            json.dumps([scenario_id, scenario["digest"], reps, seed]).encode()
        ).hexdigest()
        proposed = {
            "id": uuid.uuid4().hex,
            "scenario_id": scenario_id,
            **_job_labels(scenario),
            "status": "queued",
            "created_at": _now(),
            "reps": reps,
            "seed": seed,
            "result": None,
            "error": None,
            "correlation_id": correlation_id,
        }
        return self.submit_work(
            key,
            fingerprint,
            proposed,
            partial(self._evaluate_job, scenario, scenario["capsule"]),
            "evaluate",
        )

    def submit_schedule_baseline(
        self, snapshot_id: str, reps: int, seed: int, key: str
    ) -> dict[str, Any]:
        if (
            not 1 <= reps <= min(self.max_replications, 10)
            or not 0 <= seed <= 2**32 - 1
            or not key
            or len(key) > 200
        ):
            raise ValueError("Invalid experiment settings or request key")
        snapshot = self.repository.get("schedule_snapshots", snapshot_id)
        scenario = self.repository.get("scenarios", snapshot["scenario_id"])
        if scenario["digest"] != snapshot["scenario_digest"]:
            raise ValueError("Schedule snapshot scenario digest has changed")
        translation = build_request(scenario, snapshot)
        if translation.status != "ready":
            issues = [issue.model_dump(mode="json") for issue in translation.issues]
            raise ValueError(
                "Schedule baseline requires a scenario the scheduler can translate: "
                + json.dumps(issues)
            )
        capsule = self._schedule_capsule(scenario, snapshot)
        simulation_input = scenarios.validate_content(json.dumps(capsule, allow_nan=False))
        fingerprint = hashlib.sha256(
            json.dumps(
                ["schedule_baseline", snapshot_id, snapshot["original_file_digest"], reps, seed]
            ).encode()
        ).hexdigest()
        proposed = {
            "id": uuid.uuid4().hex,
            "scenario_id": scenario["id"],
            **_job_labels(scenario),
            "schedule_snapshot_id": snapshot_id,
            "simulation_input_digest": simulation_input.digest,
            "status": "queued",
            "created_at": _now(),
            "reps": reps,
            "seed": seed,
            "result": None,
            "error": None,
        }
        return self.submit_work(
            key,
            fingerprint,
            proposed,
            partial(self._evaluate_job, scenario, capsule),
            "simulate_schedule_baseline",
        )

    @staticmethod
    def _schedule_capsule(
        scenario: dict[str, Any],
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        capsule: dict[str, Any] = copy.deepcopy(scenario["capsule"])
        capsule["snapshot"]["id"] = snapshot["id"]
        capsule["snapshot"]["production_plan"] = [
            {
                "work_order_id": order["order_id"],
                "part": order["product"],
                "qty": order["quantity"],
                "start_date": str(order["release_second"]),
                "due_date": str(order["due_second"]),
            }
            for order in snapshot["orders"]
        ]
        capsule["experiment"]["id"] = snapshot["id"]
        capsule["provenance"]["source_scenario_digest"] = scenario["digest"]
        capsule["provenance"]["schedule_snapshot_digest"] = snapshot["original_file_digest"]
        return capsule

    def _is_canceled(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._canceled

    def job(self, job_id: str) -> dict[str, Any]:
        """Read a job from the workspace API, preserving the separate example surface."""
        row = self.repository.get("jobs", job_id)
        if row.get("surface", WORKSPACE_JOB_SURFACE) != WORKSPACE_JOB_SURFACE:
            raise KeyError(job_id)
        return row

    def cancel(self, job_id: str, *, correlation_id: str | None = None) -> dict[str, Any]:
        job = self.job(job_id)
        if job["status"] not in ("queued", "running"):
            return job
        with self._lock:
            canceled = self.repository.transition_job(
                job_id, ("queued",), {"status": "canceled", "error": None, "finished_at": _now()}
            )
            if canceled is not None:
                active = self._active.get(job_id)
                if active and active.future is not None and active.future.cancel():
                    self._active.pop(job_id)
                self._audit_job(job_id, "cancel", "canceled", correlation_id)
                return canceled
            changed = self.repository.transition_job(
                job_id, ("running",), {"status": "cancel_requested", "cancel_requested_at": _now()}
            )
            if changed is not None:
                self._canceled.add(job_id)
                self._audit_job(job_id, "cancel", "requested", correlation_id)
        return self.job(job_id)

    def _evaluate_job(
        self,
        scenario: dict[str, Any],
        capsule: dict[str, Any],
        job_id: str,
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        job = self.repository.get("jobs", job_id)
        schedule_snapshot_id = job.get("schedule_snapshot_id")
        artifact_dir = self.repository.root / "artifacts" / job_id
        result = scenarios.evaluate_capsule(
            capsule,
            artifact_dir,
            job["reps"],
            job["seed"],
            cancelled,
            piece_release=schedule_snapshot_id is not None,
        )
        if schedule_snapshot_id is not None:
            result["schedule_baseline"] = {
                "schedule_snapshot_id": schedule_snapshot_id,
                "mode": "piece_dispatch_without_enforced_plan",
            }
            result["simulation_input_digest"] = job["simulation_input_digest"]
        snapshot = result["snapshot"]
        outcomes = result.get("outcomes", [])
        result.update(
            {
                "schema_version": "1.1",
                "scenario": {
                    "id": scenario["id"],
                    "digest": scenario["digest"],
                    "parent_id": scenario["parent_id"],
                },
                "snapshot_ref": {"id": snapshot.get("id"), "as_of": snapshot.get("as_of")},
                "job": {
                    "id": job_id,
                    "status": "completed",
                    "seed": job["seed"],
                    "replications": job["reps"],
                },
                "model_validity": result.get("validity", "provisional"),
                "replication_outcomes": outcomes,
                "termination": {"status": "completed", "outcomes": outcomes},
                "evidence": {
                    "routes": [
                        f"/api/workspace/jobs/{job_id}/query",
                        f"/api/workspace/jobs/{job_id}/evidence",
                        f"/api/workspace/jobs/{job_id}/export",
                    ]
                },
            }
        )
        (artifact_dir / "result.json").write_text(
            json.dumps(result, indent=2, allow_nan=False), encoding="utf-8"
        )
        return result

    def submit_work(
        self,
        key: str,
        fingerprint: str,
        proposed: dict[str, Any],
        work: Callable[[str, Callable[[], bool]], dict[str, Any]],
        operation: str,
    ) -> dict[str, Any]:
        """Claim a job record and run `work(job_id, cancelled)` on the pool (TF-007 T-310).

        The same claim, queue bound, cancel and recovery path as `submit`; `work` returns
        the result. A replayed key returns the first job without running anything.
        """
        submission = WorkSubmission(key, fingerprint, proposed, work)
        return self.submit_work_group([submission], operation)[0]

    def submit_work_group(
        self, submissions: Sequence[WorkSubmission], operation: str
    ) -> list[dict[str, Any]]:
        """Persist a complete group before scheduling any of its work."""
        if any(not item.key or len(item.key) > 200 for item in submissions):
            raise ValueError("Invalid request key")
        with self._lock:
            if self._closed:
                raise ValueError("Workspace is shutting down")
            if self._executor_unavailable or self._unsettled:
                raise ValueError("Workspace worker state requires recovery; restart the service")
            proposals = [
                (
                    item.key,
                    item.fingerprint,
                    {
                        **item.job,
                        "operation": operation,
                        "request_fingerprint": item.fingerprint,
                        "attempt": 0,
                    },
                )
                for item in submissions
            ]
            claims = self.repository.claim_jobs(
                proposals,
                self.max_active_jobs,
            )
            for item, (_, _, proposal), (job_id, created) in zip(
                submissions, proposals, claims, strict=True
            ):
                if created:
                    active = self._active[job_id] = _ActiveWork(time.monotonic())
                    try:
                        active.future = self._pool.submit(self._execute_work, job_id, item.work)
                    except RuntimeError:
                        self._executor_unavailable = True
                        self._active.pop(job_id)
                        log.exception("Workspace job could not be scheduled: %s", job_id)
                        try:
                            self.repository.transition_job(
                                job_id,
                                ("queued",),
                                {
                                    "status": "interrupted",
                                    "error": "The worker could not start this job",
                                    "finished_at": _now(),
                                },
                            )
                        except sqlite3.Error:
                            self._unsettled.add(job_id)
                            log.exception(
                                "Unscheduled workspace job could not be recorded: %s", job_id
                            )
                    else:
                        self._audit_job(job_id, operation, "queued", proposal.get("correlation_id"))
        return [self.repository.get("jobs", job_id) for job_id, _ in claims]

    def _audit_job(
        self, job_id: str, operation: str, outcome: str, correlation_id: str | None
    ) -> None:
        try:
            self.repository.append_audit(_now(), operation, "job", job_id, outcome, correlation_id)
        except sqlite3.Error:
            log.exception("Workspace audit write failed for job %s", job_id)

    def _execute_work(
        self, job_id: str, work: Callable[[str, Callable[[], bool]], dict[str, Any]]
    ) -> None:
        try:
            self._run_work(job_id, work)
        except Exception:
            log.exception("Workspace job state could not be recorded: %s", job_id)
            with self._lock:
                self._unsettled.add(job_id)
        finally:
            with self._lock:
                self._active.pop(job_id, None)
                self._canceled.discard(job_id)

    def _run_work(
        self, job_id: str, work: Callable[[str, Callable[[], bool]], dict[str, Any]]
    ) -> None:
        active = self._active[job_id]
        try:
            with self._lock:
                if job_id in self._canceled:
                    raise InterruptedError("Run canceled")
                started_at = time.monotonic()
                started = self.repository.transition_job(
                    job_id,
                    ("queued",),
                    {
                        "status": "running",
                        "attempt": 1,
                        "started_at": _now(),
                        "queue_seconds": round(started_at - active.queued_at, 3),
                    },
                )
                if started is None:
                    return
                active.started_at = started_at
            result = work(job_id, lambda: self._is_canceled(job_id))
            if self._is_canceled(job_id):
                raise InterruptedError("Run canceled")
            changed = self.repository.transition_job(
                job_id,
                ("running",),
                {"status": "completed", "result": result, **self._finished(active)},
            )
            if changed is None:
                self._finish_cancellation(job_id, active)
        except InterruptedError:
            self._finish_cancellation(job_id, active, working=True)
        except Exception as exc:
            self._fail_work(job_id, active, exc)

    @staticmethod
    def _finished(active: _ActiveWork) -> dict[str, Any]:
        finished = {"finished_at": _now()}
        if active.started_at is not None:
            return {**finished, "run_seconds": round(time.monotonic() - active.started_at, 3)}
        return finished

    def _fail_work(self, job_id: str, active: _ActiveWork, exc: Exception) -> None:
        """Record a failed run in plain words; an unexpected error is logged, not shown."""
        if isinstance(exc, ValueError | TimeoutError | RuntimeError) and str(exc):
            error = str(exc)
        else:
            log.exception("Workspace run failed: %s", job_id)
            error = "The run failed; inspect the server log with this job ID"
        changes: dict[str, Any] = {"status": "failed", "error": error, **self._finished(active)}
        problem = getattr(exc, "problem", None)
        if isinstance(problem, dict):
            changes["problem"] = problem
        if self.repository.transition_job(job_id, ("queued", "running"), changes) is None:
            self._finish_cancellation(job_id, active)

    def _finish_cancellation(
        self, job_id: str, active: _ActiveWork, *, working: bool = False
    ) -> None:
        statuses = ("queued", "running", "cancel_requested") if working else ("cancel_requested",)
        self.repository.transition_job(
            job_id,
            statuses,
            {"status": "canceled", "error": None, **self._finished(active)},
        )

    def history(
        self,
        *,
        project: str | None = None,
        scenario: str | None = None,
        domain: str | None = None,
        request: str | None = None,
        status: str | None = None,
        since: str | None = None,
        cursor: str | None = None,
        limit: int = 100,
        as_of: str | None = None,
        whatif: str | None = None,
        summary: bool = False,
        client_projects: list[str] | None = None,
        role: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Runs newest first, filtered, with the cursor of the next page (T-307).

        A job written before T-307 has no `domain` label; its result's domain counts.
        `as_of` and `whatif` take `none` for "a normal month" and "no change" (T-310).
        """
        before = None
        if cursor is not None:
            if not cursor.isascii() or not cursor.isdigit() or len(cursor) > 19:
                raise ValueError("Invalid cursor. Use the X-Next-Cursor value of the last page")
            before = int(cursor)
            if before > 2**63 - 1:
                raise ValueError("Invalid cursor. Use the X-Next-Cursor value of the last page")
        filters: list[tuple[tuple[str, ...], str | None, str]] = [
            (("$.surface",), WORKSPACE_JOB_SURFACE, WORKSPACE_JOB_SURFACE)
        ]
        for value, paths, default in (
            (scenario, ("$.scenario_id",), None),
            (domain, ("$.domain", "$.result.domain"), "manufacturing"),
            (request, ("$.request", "$.result.request"), None),
            (status, ("$.status",), None),
            (as_of, ("$.state_as_of",), "none"),
            (whatif, ("$.whatif_id",), "none"),
        ):
            if value is not None:
                filters.append((paths, default, value))
        rows, next_cursor = self.repository.page(
            "jobs",
            filters=filters,
            created_since=_utc(since) if since is not None else None,
            before=before,
            limit=limit,
            job_summary=summary,
            job_project=project,
            job_projects=client_projects,
            job_role=role,
        )
        return rows, None if next_cursor is None else str(next_cursor)

    def compare(self, baseline_id: str, candidate_id: str) -> dict[str, Any]:
        """Strict pairwise compare: the first mismatch refuses (ValueError)."""
        a, b = (self.job(i) for i in (baseline_id, candidate_id))
        mismatches = self._mismatches(a, b)
        if mismatches:
            raise ValueError(mismatches[0])
        compared, delta = self._pair(a, b)
        return {
            "baseline_id": baseline_id,
            "candidate_id": candidate_id,
            "compared": compared,
            "delta": delta,
            "interpretation": _COMPARE_INTERPRETATION,
        }

    def compare_many(self, baseline_id: str, candidate_ids: list[str]) -> dict[str, Any]:
        """One baseline against N candidates; each candidate reports its own mismatches.

        KeyError when the baseline is missing; ValueError when it is not completed.
        """
        a = self.job(baseline_id)
        if a["status"] != "completed":
            raise ValueError("The baseline experiment must be completed")
        rows = []
        for candidate_id in candidate_ids:
            row: dict[str, Any] = {
                "candidate_id": candidate_id,
                "comparable": False,
                "mismatches": [],
                "compared": None,
                "delta": {},
            }
            try:
                b = self.job(candidate_id)
                row["mismatches"] = self._mismatches(a, b)
                if not row["mismatches"]:
                    row["compared"], row["delta"] = self._pair(a, b)
                    row["comparable"] = True
            except KeyError:
                row["mismatches"] = ["Candidate experiment not found"]
            rows.append(row)
        return {
            "baseline_id": baseline_id,
            "candidates": rows,
            "interpretation": _COMPARE_INTERPRETATION,
        }

    def _mismatches(self, a: dict[str, Any], b: dict[str, Any]) -> list[str]:
        """Every reason two experiments cannot be compared, in the strict order."""
        if any(j["status"] != "completed" for j in (a, b)):
            return ["Both experiments must be completed"]
        found = []
        if a["reps"] != b["reps"] or a["seed"] != b["seed"]:
            found.append("Compare requires matching replication count and seed")
        sa, sb = (self.repository.get("scenarios", j["scenario_id"]) for j in (a, b))
        if a["result"].get("snapshot", sa["capsule"]["snapshot"]) != b["result"].get(
            "snapshot", sb["capsule"]["snapshot"]
        ):
            found.append("Compare requires the same operational snapshot")
        if a["result"].get("domain", "manufacturing") != b["result"].get("domain", "manufacturing"):
            found.append("Compare requires the same domain")
        if a["result"]["metrics"].keys() != b["result"]["metrics"].keys():
            found.append("Compare requires compatible metric contracts")
        return found

    def _pair(
        self, a: dict[str, Any], b: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, float]]:
        """The comparison context and candidate-minus-baseline deltas of a valid pair."""
        sa, sb = (self.repository.get("scenarios", j["scenario_id"]) for j in (a, b))
        snapshot = a["result"].get("snapshot", sa["capsule"]["snapshot"])
        compared = {
            "baseline_scenario": {"id": sa["id"], "digest": sa["digest"]},
            "candidate_scenario": {"id": sb["id"], "digest": sb["digest"]},
            "snapshot_id": snapshot.get("id"),
            "snapshot_as_of": snapshot.get("as_of"),
            "seed": a["seed"],
            "replications": a["reps"],
            "domain": a["result"].get("domain", "manufacturing"),
            "metrics": sorted(a["result"]["metrics"]),
            "baseline_mode": _dispatch_mode(a["result"]),
            "candidate_mode": _dispatch_mode(b["result"]),
        }
        delta = {k: b["result"]["metrics"][k] - v for k, v in a["result"]["metrics"].items()}
        return compared, delta

    def save_draft(
        self, name: str, facts: dict[str, Any], answers: list[dict[str, str]]
    ) -> dict[str, Any]:
        json.dumps(facts, allow_nan=False)
        if len(answers) > 1000:
            raise ValueError("A building brief supports at most 1000 retained answers")
        facts = dict(facts)
        for answer in answers:
            key, value = answer.get("id"), answer.get("answer")
            if key and value:
                facts[key] = value
        questions = [
            {"id": key, "question": question}
            for key, question in (
                ("process", "What work flows through the operation, and in what sequence?"),
                ("resources", "Which people, machines, or suppliers limit the work?"),
                (
                    "demand",
                    "Which orders/cases, quantities, release dates and due dates must be modeled?",
                ),
                ("durations", "What is known about processing times and variability?"),
                (
                    "constraints",
                    "Which calendars, materials, approvals, and quality rules can block progress?",
                ),
            )
            if not facts.get(key)
        ]
        draft: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "name": name,
            "facts": facts,
            "answers": answers,
            "questions": questions,
            "created_at": _now(),
            "status": "draft",
            "next_step": "Map these facts to the capsule schema, validate, then import.",
        }
        self.repository.create("drafts", draft["id"], draft)
        return draft

    def save_model_draft(self, name: str, draft: LinearDraft) -> dict[str, Any]:
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "revision": 1,
            "name": name,
            "draft": draft.model_dump(mode="json"),
            "created_at": _now(),
            "status": "draft",
        }
        self.repository.create("model_drafts", record["id"], record)
        return record

    def compile_model_draft(self, draft_id: str) -> dict[str, Any]:
        record = self.repository.get("model_drafts", draft_id)
        return compile_draft(
            LinearDraft.model_validate(record["draft"]), draft_id, record["revision"]
        )

    def import_model_draft(self, draft_id: str) -> dict[str, Any]:
        record = self.repository.get("model_drafts", draft_id)
        compiled = self.compile_model_draft(draft_id)
        if compiled["status"] != "compiled":
            raise ValueError("Draft cannot be imported: " + json.dumps(compiled["issues"]))
        return self.import_scenario(
            json.dumps(compiled["capsule_preview"], allow_nan=False),
            record["name"],
            draft_link={
                "id": draft_id,
                "revision": record["revision"],
                "compiler_version": compiled["compiler_version"],
            },
        )

    def preview_schedule_upload(
        self,
        scenario_id: str,
        filename: str,
        content_base64: str,
        mapping: dict[str, str] | None,
    ) -> dict[str, Any]:
        scenario = self.repository.get("scenarios", scenario_id)
        if scenario["summary"]["domain"] != "manufacturing":
            raise ValueError("Schedule intake supports manufacturing scenarios only")
        as_of = scenario["capsule"]["snapshot"].get("as_of")
        try:
            if not isinstance(as_of, str) or datetime.fromisoformat(as_of).tzinfo is None:
                raise ValueError("timezone required")
        except ValueError as exc:
            raise ValueError("Scenario snapshot as_of requires an explicit timezone") from exc
        headers, rows, file_digest = decode_upload(filename, content_base64)
        products = {route["part"] for route in scenario["capsule"]["model"].get("routing", [])}
        validation = preview_mapping(headers, rows, mapping, products)
        return {
            "schema_version": "1.0",
            "scenario_id": scenario_id,
            "scenario_digest": scenario["digest"],
            "original_file_digest": file_digest,
            "headers": headers,
            "row_count": len(rows),
            "sample_rows": rows[:10],
            "time_unit": "second",
            "time_origin": "scenario_snapshot_as_of",
            "original_file_retention": "discarded_after_parse",
            **validation,
        }

    def commit_schedule_upload(
        self,
        scenario_id: str,
        filename: str,
        content_base64: str,
        original_file_digest: str,
        mapping: dict[str, str],
    ) -> dict[str, Any]:
        preview = self.preview_schedule_upload(scenario_id, filename, content_base64, mapping)
        if preview["original_file_digest"] != original_file_digest:
            raise ValueError("File digest differs from reviewed preview")
        if not preview["committable"]:
            raise ValueError(
                "Schedule mapping has unresolved row issues: " + json.dumps(preview["issues"])
            )
        scenario = self.repository.get("scenarios", scenario_id)
        snapshot = scenario["capsule"]["snapshot"]
        snapshot_digest = hashlib.sha256(
            json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "schema_version": "1.0",
            "scenario_id": scenario_id,
            "scenario_digest": scenario["digest"],
            "source_snapshot_id": snapshot.get("id"),
            "source_snapshot_digest": snapshot_digest,
            "original_file_digest": original_file_digest,
            "original_file_retention": "discarded_after_parse",
            "mapping": mapping,
            "time_unit": "second",
            "time_origin": "scenario_snapshot_as_of",
            "orders": preview["orders"],
            "created_at": _now(),
        }
        self.repository.create("schedule_snapshots", record["id"], record)
        return record

    def solve_schedule_snapshot(
        self, snapshot_id: str, backend: str, time_limit: float
    ) -> dict[str, Any]:
        """Translate the snapshot to a v2 request, solve, verify and keep the plan record.

        A scenario the translator refuses returns `status: blocked` with its named issues
        and keeps no record (COMP-013, COMP-014, REQ-083). `backend` is any registered
        solver name; another name raises `UnsupportedSolver` (COMP-028, REQ-088).
        """
        if not 0 < time_limit <= MAX_SCHEDULE_SECONDS:
            raise ValueError(f"Choose a time limit from 0 to {MAX_SCHEDULE_SECONDS} seconds")
        solver = build_solver(backend)
        schedule_snapshot = self.repository.get("schedule_snapshots", snapshot_id)
        scenario = self.repository.get("scenarios", schedule_snapshot["scenario_id"])
        translation = build_request(scenario, schedule_snapshot)
        if translation.request is None:
            return {
                "status": translation.status,
                "translator_version": translation.translator_version,
                "issues": [issue.model_dump(mode="json") for issue in translation.issues],
            }
        result = solve(
            translation.request,
            solver=solver,
            budget_seconds=time_limit,
        )
        plan_record_id = uuid.uuid4().hex
        record: dict[str, Any] = {
            "id": plan_record_id,
            **record_fields(translation.request, result),
            "scenario_id": scenario["id"],
            "scenario_digest": scenario["digest"],
            "schedule_snapshot_id": snapshot_id,
            "source_snapshot_digest": schedule_snapshot["source_snapshot_digest"],
            "translator_version": translation.translator_version,
            "problem_digest": translation.problem_digest,
            "backend": backend,
            "time_limit_seconds": time_limit,
            "time_limit_applied": result.schedule.budget_enforced,
            "result": result.model_dump(mode="json"),
            "status_explanation": _status_explanation(result, backend),
            "simulation": (
                {"status": "available"}
                if result.verified
                else {"status": "blocked", "blocker": "A verified feasible plan is required"}
            ),
            "interpretation": (
                "Verified feasible deterministic schedule for the profile's objective; "
                "stochastic delivery confidence has not been simulated."
                if result.verified
                else "No independently verified feasible schedule is available."
            ),
            "created_at": _now(),
        }
        self.repository.create("schedule_plans", record["id"], record)
        return record

    def answer_draft(self, draft_id: str, answers: list[dict[str, str]]) -> dict[str, Any]:
        previous = self.repository.get("drafts", draft_id)
        # Each answer creates a retained revision rather than discarding prior intake.
        revision = self.save_draft(
            previous["name"], previous["facts"], previous["answers"] + answers
        )
        revision["parent_id"] = draft_id
        self.repository.update("drafts", revision["id"], revision)
        return revision

    def evidence(self, job_id: str, *, offset: int = 0, limit: int = 100) -> dict[str, Any]:
        """Return bounded embedded evidence; callers never provide filesystem paths."""
        if offset < 0 or limit < 1 or limit > self.max_evidence_rows:
            raise ValueError("Invalid evidence page")
        job = self.job(job_id)
        result = job.get("result")
        evidence: list[Any] = []
        if isinstance(result, dict):
            evidence = list(result.get("outcomes", []))
            for index, sample in enumerate(result.get("per_replication", [])):
                for key in ("trace", "gate_results", "shortages", "order_forecasts", "cases"):
                    for row in sample.get(key, []):
                        evidence.append({"replication": index, "kind": key, "record": row})
        return {
            "job_id": job_id,
            "offset": offset,
            "limit": limit,
            "items": evidence[offset : offset + limit],
            "total": len(evidence),
        }
