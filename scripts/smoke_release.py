"""Exercise an installed candidate wheel and its built workspace against local fixture data."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.metadata import distribution
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from twinflow.application.backup import backup_workspace, restore_workspace
from twinflow.service.auth import add_token, token_sha256
from twinflow.service.signing import generate_signing_key

_HOST = "127.0.0.1"
_ORIGIN = "https://operator.example"
_WORKSPACE = "/api/workspace"


@dataclass(frozen=True)
class Response:
    headers: http.client.HTTPMessage
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


def request(
    port: int,
    path: str,
    *,
    token: str | None = None,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: dict[str, Any] | bytes | None = None,
    status: int = 200,
) -> Response:
    outgoing = dict(headers or {})
    if token is not None:
        outgoing["Authorization"] = f"Bearer {token}"
    if isinstance(data, dict):
        outgoing["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    connection = http.client.HTTPConnection(_HOST, port, timeout=5)
    try:
        connection.request(method, path, body=data, headers=outgoing)
        response = connection.getresponse()
        body = response.read()
        if response.status != status:
            raise RuntimeError(
                f"{method} {path} returned HTTP {response.status}, expected {status}"
            )
        return Response(response.headers, body)
    finally:
        connection.close()


@contextmanager
def serving(
    staging: Path, workspace: Path, web: Path, examples: Path, tokens: Path, signing_key: Path
) -> Iterator[int]:
    with socket.socket() as sock:
        sock.bind((_HOST, 0))
        port = sock.getsockname()[1]
    env = {
        **os.environ,
        "TWINFLOW_TOKENS_FILE": str(tokens),
        "TWINFLOW_SIGNING_KEY_FILE": str(signing_key),
        "TWINFLOW_ALLOWED_HOSTS": _HOST,
        "TWINFLOW_CORS_ORIGINS": _ORIGIN,
        "TWINFLOW_MCP_ALLOWED_ORIGINS": "",
        "TWINFLOW_PROCESS_PORT": "",
        "TWINFLOW_OPERATIONAL_PROFILES_FILE": "",
    }
    command = [
        sys.executable,
        "-I",
        "-m",
        "twinflow.service.serve",
        "--host",
        _HOST,
        "--port",
        str(port),
        "--workspace-root",
        str(workspace),
        "--web-root",
        str(web),
        "--models-root",
        str(examples),
    ]
    log_path = staging / f"service-{port}.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - fixed interpreter and release smoke arguments
            command, cwd=staging, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError("Candidate service exited during startup")
                try:
                    request(port, "/ready")
                except (OSError, RuntimeError):
                    time.sleep(0.1)
                else:
                    break
            else:
                raise RuntimeError("Candidate service never became ready")
            yield port
        except Exception:
            print(log_path.read_text(errors="replace")[-4000:], file=sys.stderr)
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError("Candidate service did not drain and stop") from None


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise RuntimeError(detail)


def _check_web(port: int, web: Path) -> None:
    build = json.loads((web / "workspace-build.json").read_text(encoding="utf-8"))
    _require(
        build["version"] == distribution("twinflow").version,
        "The web build and installed wheel have different release versions",
    )
    index = (web / "index.html").read_bytes()
    shell = request(port, "/?page=help")
    _require(shell.body == index, "Bundled workspace HTML was not served")
    _require(shell.headers.get("Cache-Control") == "no-cache", "Workspace HTML can become stale")
    asset = re.search(rb'src="(/assets/[^"]+\.js)"', index)
    if asset is None:
        raise RuntimeError("Bundled workspace HTML did not reference a built script")
    path = asset.group(1).decode()
    script = request(port, path)
    _require(
        script.body == (web / path.lstrip("/")).read_bytes(),
        "Bundled JavaScript was not served from the API origin",
    )
    _require(
        script.headers.get("Cache-Control") == "public, max-age=31536000, immutable",
        "Fingerprint-named JavaScript was not marked immutable",
    )


def _import_project(port: int, token: str, fixture: Path) -> tuple[str, str]:
    with BytesIO() as archive:
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("office.twin.yaml", fixture.read_bytes())
        content = archive.getvalue()
    boundary = "twinflow-release-smoke"
    data = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="name"\r\n\r\n'
        f"Release smoke\r\n--{boundary}\r\n"
        'Content-Disposition: form-data; name="archive"; filename="project.zip"\r\n'
        "Content-Type: application/zip\r\n\r\n"
    ).encode()
    project = request(
        port,
        f"{_WORKSPACE}/projects",
        token=token,
        method="POST",
        data=data + content + f"\r\n--{boundary}--\r\n".encode(),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        status=201,
    ).json()
    scenario = request(
        port,
        f"{_WORKSPACE}/projects/{project['id']}/import",
        token=token,
        method="POST",
        data={"file": "office.twin.yaml"},
        status=201,
    ).json()
    return str(project["id"]), str(scenario["id"])


def _evaluate(port: int, token: str, scenario_id: str) -> dict[str, Any]:
    job = request(
        port,
        f"{_WORKSPACE}/scenarios/{scenario_id}/evaluate",
        token=token,
        method="POST",
        data={"reps": 1, "seed": 42, "request_key": "release-smoke"},
        status=202,
    ).json()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = request(port, f"{_WORKSPACE}/jobs/{job['id']}", token=token).json()
        if job["status"] not in ("queued", "running"):
            _require(job["status"] == "completed" and bool(job["result"]), "Fixture run failed")
            return dict(job)
        time.sleep(0.1)
    raise RuntimeError("Fixture run did not finish")


def _check_exports(port: int, token: str, project: str, job: dict[str, Any], fixture: Path) -> None:
    path = f"{_WORKSPACE}/jobs/{job['id']}/export"
    request(port, path, status=401)
    evidence = request(port, path, token=token, headers={"Origin": _ORIGIN})
    _require(
        evidence.headers.get_content_type() == "application/json"
        and "experiment-evidence.json" in evidence.headers.get("Content-Disposition", "")
        and evidence.headers.get("Cache-Control") == "no-store",
        "Unexpected protected evidence response",
    )
    _require(
        "content-disposition" in evidence.headers.get("Access-Control-Expose-Headers", "").lower(),
        "Cross-origin clients cannot read download filename metadata",
    )
    _require(evidence.json()["result"] == job["result"], "Experiment evidence changed")
    bundle = request(port, f"{_WORKSPACE}/projects/{project}/download", token=token)
    _require(bundle.headers.get_content_type() == "application/zip", "Wrong project export type")
    with zipfile.ZipFile(BytesIO(bundle.body)) as archive:
        _require(archive.read("office.twin.yaml") == fixture.read_bytes(), "Project upload changed")


def _check_action_roles(port: int, reader: str, planner: str, admin: str, job_id: str) -> None:
    proposals = f"{_WORKSPACE}/proposals"
    body = {"job_id": job_id, "action": {"type": "review_schedule"}}
    request(port, proposals, token=reader, method="POST", data=body, status=403)
    proposal = request(port, proposals, token=planner, method="POST", data=body, status=201).json()
    base = f"{proposals}/{proposal['id']}"
    approved = {"reviewed_digest": proposal["proposal"]["digest"]}
    request(port, f"{base}/approve", token=planner, method="POST", data=approved, status=403)
    approval = request(
        port, f"{base}/approve", token=admin, method="POST", data=approved, status=201
    ).json()
    _require(approval["approved_by"] == "staging-admin", "Approval caller identity was lost")
    receipt = request(
        port,
        f"{base}/dry-run",
        token=admin,
        method="POST",
        data={
            "approval_id": approval["approval_id"],
            "request_key": "release-dry-run",
            "current_revision": proposal["proposal"]["expected_operational_revision"],
        },
    ).json()
    _require(
        receipt["mode"] == "dry_run" and receipt["entry"]["status"] == "sent",
        "Governed dry-run workflow did not complete",
    )


def _import_operational_fixture(port: int, planner: str) -> tuple[dict[str, Any], dict[str, Any]]:
    event = {
        "site_id": "smoke-site",
        "source": "demo-erp",
        "event_id": "order-100-created",
        "source_revision": "1",
        "occurred_at": "2026-01-01T08:00:00Z",
        "ingested_at": "2026-01-01T08:01:00Z",
        "entity_type": "order",
        "entity_id": "order-100",
        "event_type": "order_created",
        "payload": {"quantity": 10},
    }
    receipt = request(
        port,
        f"{_WORKSPACE}/data/source-batches",
        token=planner,
        method="POST",
        data={
            "site_id": event["site_id"],
            "source": event["source"],
            "batch_id": "first-page",
            "mapping_revision": "demo-1",
            "next_cursor": "page-2",
            "records": [event],
        },
        status=201,
    ).json()
    snapshot = request(
        port,
        f"{_WORKSPACE}/data/snapshots",
        token=planner,
        method="POST",
        data={"site_id": event["site_id"], "known_at": "2026-01-01T09:00:00Z"},
        status=201,
    ).json()
    _require(
        receipt["inserted"] == 1
        and snapshot["source_batches"][0]["batch_id"] == receipt["batch"]["batch_id"],
        "Operational fixture lost its source batch",
    )
    snapshot_id = snapshot["snapshot_id"]
    retained = request(port, f"{_WORKSPACE}/data/snapshots/{snapshot_id}", token=planner).json()
    _require(retained == {"id": snapshot_id, **snapshot}, "Saved snapshot changed its evidence")
    return receipt, retained


def _check_restored_source(
    port: int, reader: str, receipt: dict[str, Any], snapshot: dict[str, Any]
) -> None:
    data = f"{_WORKSPACE}/data"
    scope = "site_id=smoke-site&source=demo-erp"
    _require(
        request(port, f"{data}/source-cursor?{scope}", token=reader).json()["cursor"] == "page-2",
        "Restore lost the source cursor",
    )
    _require(
        request(port, f"{data}/source-batches?{scope}&batch_id=first-page", token=reader).json()
        == receipt,
        "Restore lost the exact source receipt",
    )
    snapshot_id = snapshot["snapshot_id"]
    _require(
        request(port, f"{data}/snapshots/{snapshot_id}", token=reader).json() == snapshot,
        "Restore changed operational snapshot evidence",
    )


def smoke_release(web: Path, examples: Path, fixture: Path) -> dict[str, object]:
    package = distribution("twinflow")
    direct_url = json.loads(package.read_text("direct_url.json") or "{}")
    _require(
        "archive_info" in direct_url and direct_url.get("url", "").endswith(".whl"),
        "Install the candidate wheel before running the release smoke",
    )
    with TemporaryDirectory(prefix="twinflow-release-smoke-") as temporary:
        staging = Path(temporary)
        workspace, registry = staging / "workspace", staging / "tokens.json"
        signing_key = staging / "signing.key"
        generate_signing_key(signing_key)
        reader = add_token(registry, caller_id="staging-reader", scopes=["read"], days=None)
        planner = add_token(
            registry, caller_id="staging-planner", scopes=["read", "plan"], days=None
        )
        admin = add_token(registry, caller_id="staging-admin", scopes=["admin"], days=None)
        with serving(staging, workspace, web, examples, registry, signing_key) as port:
            _check_web(port, web)
            runtime = request(port, f"{_WORKSPACE}/runtime", token=reader).json()
            _require(runtime["version"] == package.version, "API did not serve the wheel version")
            contracts = request(port, f"{_WORKSPACE}/tool-contracts", token=reader).json()
            _require(
                all(
                    contracts.get(key)
                    for key in (
                        "event_example",
                        "scheduling_example",
                        "demand_forecast_example",
                        "forecast_calibration_example",
                    )
                ),
                "Release bundle is missing its documented examples",
            )
            calibration = request(
                port,
                f"{_WORKSPACE}/data/calibrations",
                token=planner,
                method="POST",
                data=contracts["forecast_calibration_example"],
                status=201,
            ).json()
            _require(
                calibration["assessment"]["status"] == "awaiting_review",
                "Bundled calibration fixture did not meet its review threshold",
            )
            project, scenario = _import_project(port, planner, fixture)
            job = _evaluate(port, planner, scenario)
            _check_exports(port, reader, project, job, fixture)
            _check_action_roles(port, reader, planner, admin, job["id"])
            receipt, snapshot = _import_operational_fixture(port, planner)

        replacement = add_token(registry, caller_id="staging-reader", scopes=["read"], days=None)
        document = json.loads(registry.read_text())
        document["tokens"] = [
            entry for entry in document["tokens"] if entry["token_sha256"] != token_sha256(reader)
        ]
        registry.write_text(json.dumps(document), encoding="utf-8")
        with serving(staging, workspace, web, examples, registry, signing_key) as port:
            request(port, "/api/health", token=reader, status=401)
            _check_exports(port, replacement, project, job, fixture)

        archive, restored = staging / "backup.zip", staging / "restored"
        backup_started = time.monotonic()
        manifest = backup_workspace(workspace, archive)
        recovery_started = time.monotonic()
        restore_workspace(archive, restored)
        with serving(staging, restored, web, examples, registry, signing_key) as port:
            _check_exports(port, replacement, project, job, fixture)
            _check_restored_source(port, replacement, receipt, snapshot)
            calibration_id = calibration["id"]
            _require(
                request(
                    port, f"{_WORKSPACE}/data/calibrations/{calibration_id}", token=replacement
                ).json()
                == calibration,
                "Restore changed retained forecast calibration evidence",
            )
            recovered_at = time.monotonic()
        evidence = {
            "version": package.version,
            "fixture": fixture.name,
            "archive_bytes": archive.stat().st_size,
            "backup_seconds": round(recovery_started - backup_started, 3),
            "restore_and_verify_seconds": round(recovered_at - recovery_started, 3),
            "record_counts": manifest["record_counts"],
        }
    print(f"Twinflow {package.version} candidate passed bundled web, roles, rotation and recovery")
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", required=True, type=Path)
    parser.add_argument("--examples", required=True, type=Path)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--report", type=Path, help="write local restore timing and record counts")
    args = parser.parse_args()
    report = smoke_release(
        args.web.resolve(strict=True),
        args.examples.resolve(strict=True),
        args.fixture.resolve(strict=True),
    )
    if args.report is not None:
        serialized = json.dumps(report, indent=2, sort_keys=True)
        args.report.write_text(serialized + "\n", encoding="utf-8")
