from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient

from twinflow.application.repository import WorkspaceRepository
from twinflow.application.workspace import Workspace, WorkSubmission
from twinflow.service import app
from twinflow.service.settings import ServiceSettings


def _wait_status(client: TestClient, url: str, expected: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        payload = client.get(url).json()
        if payload["status"] == expected:
            return dict(payload)
        time.sleep(0.02)
    pytest.fail(f"{url} never reported {expected!r}")


def test_example_jobs_share_admission_and_survive_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()

    def run(*_args: Any) -> dict[str, Any]:
        entered.set()
        assert release.wait(5)
        return {"metric": 9}

    monkeypatch.setattr(app, "_run_work", run)
    settings = ServiceSettings(max_active_jobs=1)
    example = {"model": "cnc-shop", "reps": 1}
    with TestClient(app.create_app(workspace_root=tmp_path, settings=settings)) as client:
        loaded = client.post("/api/workspace/examples/load", json={"example_id": "capsule-office"})
        assert loaded.status_code == 201, loaded.text
        scenario_id = loaded.json()["id"]
        pending = client.post(
            "/api/run", json=example, headers={"X-Correlation-ID": "example-proof"}
        )
        assert pending.status_code == 200, pending.text
        legacy = pending.json()
        assert legacy["status"] == "running"
        job_id = legacy["id"]
        try:
            assert entered.wait(5)
            runtime = client.get("/api/workspace/runtime").json()
            assert runtime["jobs"] == {"running": 1}
            assert runtime["workers"]["running"] == 1
            assert runtime["workers"]["oldest_running_seconds"] is not None
            assert runtime["dependencies"] == {"database": "available", "storage": "available"}
            assert runtime["planning"]["running_after_timeout"] == 0
            assert client.get("/api/workspace/jobs").json() == []
            assert client.get(f"/api/workspace/jobs/{job_id}").status_code == 404
            limited = client.post(
                f"/api/workspace/scenarios/{scenario_id}/evaluate",
                json={"reps": 1, "seed": 7, "request_key": "workspace-proof"},
            )
            assert limited.status_code == 409 and "queue is full" in limited.json()["detail"]
        finally:
            release.set()
        completed = _wait_status(client, f"/api/jobs/{job_id}", "done")
        assert completed["result"] == {"metric": 9}

    with TestClient(app.create_app(workspace_root=tmp_path, settings=settings)) as client:
        assert client.get("/api/jobs").json() == [completed]
        assert client.get(f"/api/jobs/{job_id}").json() == completed
    repository = WorkspaceRepository(tmp_path)
    row = repository.get("jobs", job_id)
    assert row["attempt"] == 1 and row["run_seconds"] >= 0 and row["queue_seconds"] >= 0
    assert row["created_at"] <= row["started_at"] <= row["finished_at"]
    events = repository.audit_events()
    assert any(
        event["object_id"] == job_id and event["correlation_id"] == "example-proof"
        for event in events
    )


def test_cancel_queued_job_releases_capacity_without_running_it(tmp_path: Path) -> None:
    first, second, release = Event(), Event(), Event()
    unexpected = Event()
    workspace = Workspace(tmp_path, max_active_jobs=3)

    def push(identity: str, entered: Event) -> WorkSubmission:
        def compute(_: str, __: Any) -> dict[str, Any]:
            entered.set()
            assert release.wait(5)
            return {}

        return WorkSubmission(
            identity,
            identity,
            {"id": identity, "created_at": workspace.now(), "status": "queued"},
            compute,
        )

    try:
        workspace.submit_work_group(
            [push("first", first), push("second", second), push("cancel", unexpected)],
            "test",
        )
        assert first.wait(5) and second.wait(5)
        assert workspace.worker_status()["queued"] == 1
        canceled = workspace.cancel("cancel")
        assert canceled["status"] == "canceled" and canceled["attempt"] == 0
        replacement = workspace.submit_work_group([push("replacement", Event())], "test")[0]
        assert replacement["status"] == "queued"
    finally:
        release.set()
        workspace.close()
    assert not unexpected.is_set()


def test_unrecorded_worker_result_degrades_readiness_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = WorkspaceRepository.transition_job

    def transition(
        self: WorkspaceRepository,
        job_id: str,
        expected: tuple[str, ...],
        changes: dict[str, Any],
    ) -> dict[str, Any] | None:
        if changes["status"] in {"completed", "failed"}:
            raise sqlite3.OperationalError("Injected workspace write failure")
        return original(self, job_id, expected, changes)

    monkeypatch.setattr(WorkspaceRepository, "transition_job", transition)
    monkeypatch.setattr(app, "_run_work", lambda *_: {"metric": 9})
    example = {"model": "cnc-shop", "reps": 1}
    with TestClient(app.create_app(workspace_root=tmp_path)) as client:
        submitted = client.post("/api/run", json=example)
        assert submitted.status_code == 200, submitted.text
        job_id = submitted.json()["id"]
        assert _wait_status(client, "/ready", "not_ready") == {"status": "not_ready"}
        runtime = client.get("/api/workspace/runtime").json()
        assert runtime["workers"]["unsettled"] == 1
        assert client.post("/api/run", json=example).status_code == 409

    monkeypatch.setattr(WorkspaceRepository, "transition_job", original)
    with TestClient(app.create_app(workspace_root=tmp_path)) as client:
        assert client.get("/ready").json() == {"status": "ready"}
        assert client.get("/api/workspace/runtime").json()["workers"]["recovered_on_startup"] == 1
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["status"] == "error" and job["result"] is None
        assert "restarted" in job["error"]


def test_unavailable_executor_records_refusal_and_degrades_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace(tmp_path)

    def broken_executor(*_args: Any) -> None:
        raise RuntimeError("Injected executor failure")

    monkeypatch.setattr(workspace._pool, "submit", broken_executor)
    submission = WorkSubmission(
        "unscheduled",
        "unscheduled",
        {"id": "unscheduled", "status": "queued", "created_at": workspace.now()},
        lambda *_: pytest.fail("An unscheduled job must not run"),
    )
    try:
        job = workspace.submit_work_group([submission], "test")[0]
        assert job["status"] == "interrupted" and job["attempt"] == 0
        state = workspace.worker_status()
        assert state["status"] == "degraded" and state["executor_available"] is False
        assert state["queued"] == 0
        with pytest.raises(ValueError, match="requires recovery"):
            workspace.submit_work_group([submission], "test")
    finally:
        workspace.close()
