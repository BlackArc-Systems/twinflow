from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from twinflow.application.repository import WorkspaceRepository
from twinflow.service.app import create_app
from twinflow.service.auth import add_token
from twinflow.service.settings import ServiceSettings


def test_dry_run_operator_scopes_and_verified_approval_identity(tmp_path: Path) -> None:
    registry = tmp_path / "tokens.json"
    workspace = tmp_path / "workspace"
    reader = add_token(registry, caller_id="reader", scopes=["read"], days=None)
    planner = add_token(registry, caller_id="planner", scopes=["read", "plan"], days=None)
    reviewer = add_token(registry, caller_id="review-service", scopes=["admin"], days=None)

    def headers(token: str, correlation_id: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "X-Correlation-ID": correlation_id}

    settings = ServiceSettings(tokens_file=registry)
    with TestClient(create_app(workspace_root=workspace, settings=settings)) as client:
        proposals = "/api/workspace/proposals"
        as_reader = headers(reader, "read-proof")
        as_planner = headers(planner, "plan-proof")
        as_admin = headers(reviewer, "approval-proof")
        assert client.get(proposals).status_code == 401
        assert client.get(proposals, headers=as_reader).json() == []
        assert client.get(proposals, headers=as_admin).status_code == 403
        loaded = client.post(
            "/api/workspace/examples/load",
            headers=as_planner,
            json={"example_id": "capsule-office"},
        )
        assert loaded.status_code == 201, loaded.text
        scenario = loaded.json()["id"]
        job = client.post(
            f"/api/workspace/scenarios/{scenario}/evaluate",
            headers=as_planner,
            json={"reps": 1, "seed": 7, "request_key": "action-proof"},
        ).json()
        deadline = time.monotonic() + 5
        while job["status"] in {"queued", "running"} and time.monotonic() < deadline:
            time.sleep(0.02)
            job = client.get(f"/api/workspace/jobs/{job['id']}", headers=as_reader).json()
        assert job["status"] == "completed", job

        body = {"job_id": job["id"], "action": {"type": "review_schedule"}}
        assert client.post(proposals, headers=as_reader, json=body).status_code == 403
        proposed = client.post(proposals, headers=as_planner, json=body)
        assert proposed.status_code == 201, proposed.text
        row = proposed.json()
        assert row["created_by"] == "planner"
        data = row["proposal"]
        target = f"{proposals}/{row['id']}"
        approval = {"reviewed_digest": data["digest"], "reviewer": "typed display name"}
        assert (
            client.post(f"{target}/approve", headers=as_planner, json=approval).status_code == 403
        )
        signed = client.post(f"{target}/approve", headers=as_admin, json=approval)
        assert signed.status_code == 201, signed.text
        assert signed.json()["approved_by"] == "review-service"
        delivery = {
            "approval_id": signed.json()["approval_id"],
            "request_key": "test-dry-run",
            "current_revision": data["expected_operational_revision"],
        }
        assert (
            client.post(f"{target}/dry-run", headers=as_planner, json=delivery).status_code == 403
        )
        result = client.post(f"{target}/dry-run", headers=as_admin, json=delivery)
        assert result.status_code == 200 and result.json()["mode"] == "dry_run"
        assert result.json()["entry"]["status"] == "sent"

    events = WorkspaceRepository(workspace).audit_events()
    assert any(
        entry["operation"] == "approve_dry_run"
        and entry["caller_id"] == "review-service"
        and entry["correlation_id"] == "approval-proof"
        and entry["outcome"] == "approved"
        for entry in events
    )
    assert any(
        entry["operation"] == "deliver_dry_run"
        and entry["caller_id"] == "planner"
        and entry["correlation_id"] == "plan-proof"
        and entry["outcome"] == "denied"
        for entry in events
    )
