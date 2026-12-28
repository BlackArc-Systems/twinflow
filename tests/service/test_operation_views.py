"""Saved Operations views follow the authenticated caller across restarts and recovery."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from process_api_helpers import upload

from twinflow.application.backup import backup_workspace, restore_workspace
from twinflow.application.repository import WorkspaceRepository
from twinflow.service.app import create_app
from twinflow.service.auth import token_sha256
from twinflow.service.settings import ServiceSettings

URL = "/api/workspace/operation-views"


def test_views_require_a_known_project_and_supported_filter(client: TestClient) -> None:
    project = upload(client)
    body = {"name": " Late work ", "queue": "risks", "project": project["id"]}
    for invalid in ({"name": "   "}, {"queue": "other"}, {"caller_id": "spoofed"}):
        assert client.post(URL, json={**body, **invalid}).status_code == 422
    assert client.post(URL, json={**body, "project": "unknown"}).status_code == 404
    saved = client.post(URL, json=body)
    assert saved.status_code == 201, saved.text
    assert saved.json()["name"] == "Late work"
    assert client.post(URL, json={**body, "name": "late WORK"}).status_code == 409
    assert client.post(URL, json={**body, "project": None}).status_code == 201
    response = client.get(URL, params={"project": project["id"]})
    assert response.json()["rows"] == [saved.json()]
    assert "no-store" in response.headers["cache-control"]


def test_caller_isolation_recovery_and_record_scope(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    registry = tmp_path / "callers.json"
    entries = []
    headers = {}
    for caller in ("planner", "second", "reader"):
        token = f"example-{caller}-local-test-only"
        headers[caller] = {"Authorization": f"Bearer {token}"}
        entries.append(
            {
                "caller_id": caller,
                "token_sha256": token_sha256(token),
                "scopes": ["read"] if caller == "reader" else ["read", "plan"],
            }
        )
    registry.write_text(json.dumps({"tokens": entries}))
    registry.chmod(0o600)
    settings = ServiceSettings(tokens_file=registry, allowed_hosts=("testserver",))
    body = {"name": "Review failures", "queue": "runs"}
    with TestClient(create_app("examples", workspace_root=root, settings=settings)) as client:
        assert client.get(URL).status_code == 401
        assert client.post(URL, headers=headers["reader"], json=body).status_code == 403
        saved = client.post(URL, headers=headers["planner"], json=body)
        assert saved.status_code == 201, saved.text
        row = saved.json()
        assert "caller_id" not in row
        delete_url = f"{URL}/{row['id']}"
        assert client.get(URL, headers=headers["second"]).json()["rows"] == []
        assert client.delete(delete_url, headers=headers["second"]).status_code == 404
        assert client.delete(delete_url, headers=headers["reader"]).status_code == 403
        assert client.post(URL, headers=headers["second"], json=body).status_code == 201
    repo = WorkspaceRepository(root)
    repo.create("drafts", row["id"], {"caller_id": "planner"})
    archive = tmp_path / "test.zip"
    backup_workspace(root, archive)
    restored = tmp_path / "restored"
    restore_workspace(archive, restored)
    with TestClient(create_app("examples", workspace_root=restored, settings=settings)) as client:
        assert client.get(URL, headers=headers["planner"]).json()["rows"] == [row]
        assert client.delete(delete_url, headers=headers["planner"]).status_code == 204
        assert client.get(URL, headers=headers["planner"]).json()["rows"] == []
        assert len(client.get(URL, headers=headers["second"]).json()["rows"]) == 1
    repo = WorkspaceRepository(restored)
    assert repo.get("drafts", row["id"]) == {"caller_id": "planner"}
    assert any(
        event["operation"] == "remove_operation_view" and event["caller_id"] == "planner"
        for event in repo.audit_events()
    )
