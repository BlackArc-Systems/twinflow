from __future__ import annotations

import json
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.process.process_canvas_helpers import tiny_canvas

from twinflow.actions import Approval, DryRunSink, Proposal, TransactionalOutbox
from twinflow.application.backup import backup_workspace, restore_workspace
from twinflow.application.process_port import ModuleProcessPort
from twinflow.application.process_workspace import ProcessWorkspace
from twinflow.application.workspace import Workspace
from twinflow.data import FreshnessRule, SnapshotBuilder, SQLiteEventStore, parse_event
from twinflow.data.models import SourceBatch
from twinflow.report.decision_store import DecisionStore

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
PROCESS_FILES = [
    ("process.json", json.dumps(tiny_canvas()).encode()),
    ("twin.yaml", b"canvas: process.json\nwarmup_days: 0\nhorizon_days: 8\n"),
    (
        "process-defaults.yaml",
        b"compile: {workers: 1, drain_days: 5, window: {min_won_jobs: 3, max_days: 8}}\n"
        b"analysis: {sweep: {volume_xs: [1], replications: 1}}\n",
    ),
    ("state.yaml", b"as_of: 2026-12-01\nopen_jobs: data/open-jobs.csv\n"),
    ("data/open-jobs.csv", b"job_id,step,due,left_hours\nBO-1,bill,2026-12-02,0.1\n"),
]


def _completed(workspace: Workspace, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = workspace.repository.get("jobs", job_id)
        if job["status"] not in ("queued", "running"):
            assert job["status"] == "completed", job["error"]
            return job
        time.sleep(0.02)
    pytest.fail("Workspace job did not finish")


def test_workspace_backup_reopens_complete_operational_evidence(tmp_path: Path) -> None:
    source = tmp_path / "source"
    workspace = Workspace(source, EXAMPLES)
    try:
        process = ProcessWorkspace(workspace, ModuleProcessPort())
        project = process.projects.create("Example", PROCESS_FILES)
        project_id = project["id"]
        process.projects.import_process(project_id)
        change = {"path": "lanes[sales].people", "value": 4}
        process.setup.edit(project_id, {"changes": [change]})
        updated = process.setup.save(project_id, "c1", "Sales coverage")
        assert updated["imported"]["config_version"] == "c2"
        run_input = {
            "request": "improve",
            "config_version": "c2",
            "settings": {"runs": 1, "seed": 7},
            "request_key": "process-proof",
        }
        run_id = process.runs.submit(project_id, run_input)["jobs"][0]["id"]
        run = _completed(workspace, run_id)
        assert run["result"]["metrics"]["cost_per_job"] > 0
        client_id = process.portfolio.clients()[0]["id"]
        portfolio = process.portfolio.portfolio(client_id)
        assert portfolio["processes"][0]["run_id"] == run_id

        scenario = workspace.load_example("capsule-office")
        scenario_id = scenario["id"]
        experiment_id = workspace.submit(scenario_id, 1, 7, "scenario-proof")["id"]
        experiment = _completed(workspace, experiment_id)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        events = SQLiteEventStore(source / "operational-data.sqlite")
        record = json.loads(
            (EXAMPLES / "data/operational-events.jsonl").read_text().splitlines()[0]
        )
        event = parse_event(
            {
                **record,
                "site_id": "shop",
                "occurred_at": now.isoformat(),
                "ingested_at": now.isoformat(),
            }
        )
        batch = SourceBatch("shop", event.source, "batch-1", "mapping-1", None, "position-1")
        receipt = events.ingest_batch(batch, [event])
        snapshot = SnapshotBuilder(
            events, freshness_rules=[FreshnessRule("source", 60, source=event.source)]
        ).as_known_at(now, site_id="shop", save=True)
        assert snapshot.ready
        proposal = Proposal.create("proposal", scenario_id, experiment_id, "r1", {"type": "check"})
        outbox = TransactionalOutbox(source / "actions.sqlite3")
        outbox.register_approval(
            Approval(
                "review", proposal.digest, "Reviewer", frozenset({"check"}), now + timedelta(days=1)
            )
        )
        outbox_entry = outbox.submit(proposal, "review", "outbox-proof", now=now)
        outbox.dispatch_pending(DryRunSink(), current_operational_revision="r1", now=now)
        DecisionStore(source).publish("run", "saved", {"run_id": run_id})
        workspace.repository.append_audit(workspace.now(), "archive-test", "job", run_id, "saved")
        audit = workspace.repository.audit_events()
        scratch = process.store.base(project_id) / "work" / "copy"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "derived.txt").write_text("temporary", encoding="utf-8")
        (source / "external-settings.txt").write_text("operator configuration", encoding="utf-8")
    finally:
        workspace.close()

    archive = tmp_path / "workspace.zip"
    manifest = backup_workspace(source, archive)
    assert manifest["schema_version"] == 2
    assert str(scratch.relative_to(source) / "derived.txt") not in manifest["files"]
    assert "external-settings.txt" not in manifest["files"]
    restored = tmp_path / "restored"
    restored.mkdir()
    assert restore_workspace(archive, restored) == manifest

    workspace = Workspace(restored, EXAMPLES)
    try:
        process = ProcessWorkspace(workspace, ModuleProcessPort())
        restored_events = SQLiteEventStore(restored / "operational-data.sqlite")
        assert restored_events.raw_record(event.identity) == event.raw_record
        assert restored_events.source_cursor("shop", event.source) == "position-1"
        assert restored_events.source_batch("shop", event.source, batch.batch_id) == receipt
        assert restored_events.ingest_batch(batch, [event]) == receipt
        assert restored_events.snapshot_document(snapshot.snapshot_id) == events.snapshot_document(
            snapshot.snapshot_id
        )
        assert process.projects.view(project_id)["files"] == updated["files"]
        assert process.store.versions(project_id)[-1]["note"] == "Sales coverage"
        assert process.store.state_path(project_id, "s-2026-12-01").is_file()
        assert process.store.version_tables(project_id, "c2") is not None
        assert process.portfolio.portfolio(client_id)["processes"] == portfolio["processes"]
        assert workspace.repository.get("jobs", run_id)["result"] == run["result"]
        assert process.runs.submit(project_id, run_input)["jobs"][0]["id"] == run_id
        assert workspace.submit(scenario_id, 1, 7, "scenario-proof")["id"] == experiment_id
        assert workspace.repository.get("jobs", experiment_id)["result"] == experiment["result"]
        assert (restored / "artifacts" / experiment_id / "result.json").is_file()
        assert workspace.repository.audit_events() == audit
        assert DecisionStore(restored).load("run", "saved") == {"run_id": run_id}
        assert (
            TransactionalOutbox(restored / "actions.sqlite3").get(outbox_entry.entry_id).status
            == "sent"
        )
    finally:
        workspace.close()


def test_legacy_backup_restores_and_reports_omitted_roots(tmp_path: Path) -> None:
    source = tmp_path / "source"
    workspace = Workspace(source)
    try:
        project = workspace.projects.create("Example", [("input.txt", b"content")])
    finally:
        workspace.close()
    current = tmp_path / "current.zip"
    manifest = backup_workspace(source, current)
    legacy = tmp_path / "legacy.zip"
    with zipfile.ZipFile(current) as incoming, zipfile.ZipFile(legacy, "w") as outgoing:
        database = "workspace.sqlite3"
        outgoing.writestr(database, incoming.read(database))
        outgoing.writestr(
            "manifest.json",
            json.dumps({"schema_version": 1, "files": {database: manifest["files"][database]}}),
        )
    restored = tmp_path / "restored"
    restored_manifest = restore_workspace(legacy, restored)
    assert restored_manifest["schema_version"] == 1
    assert restored_manifest["omitted_roots"] == ["projects", "process", "decisions"]
    workspace = Workspace(restored)
    try:
        assert workspace.projects.get(project["id"])["name"] == "Example"
    finally:
        workspace.close()


def test_workspace_restore_refuses_mismatched_record_counts(tmp_path: Path) -> None:
    source = tmp_path / "source"
    Workspace(source).close()
    original = tmp_path / "original.zip"
    manifest = backup_workspace(source, original)
    manifest["record_counts"]["workspace.sqlite3"]["records"] += 1
    inconsistent = tmp_path / "inconsistent.zip"
    with zipfile.ZipFile(original) as incoming, zipfile.ZipFile(inconsistent, "w") as outgoing:
        outgoing.writestr("workspace.sqlite3", incoming.read("workspace.sqlite3"))
        outgoing.writestr("manifest.json", json.dumps(manifest))
    target = tmp_path / "restored"
    with pytest.raises(ValueError, match="record counts do not match"):
        restore_workspace(inconsistent, target)
    assert not target.exists()
