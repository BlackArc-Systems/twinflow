"""Replay one site-scoped operational fixture through CLI, SDK/REST, and MCP clients."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from mcp.client.stdio import StdioServerParameters

import mcp
from twinflow.sdk import TwinflowClient, TwinflowError
from twinflow.service.app import create_app

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
FIXTURE = EXAMPLES / "data" / "operational-events.jsonl"
SITE_ID = "plant-east"
AUTHORITY_REVISION = "plant-east-map-1"
AUTHORITY = {
    "order": {"quantity": "demo-erp", "status": "demo-erp", "promised_date": "demo-erp"},
    "operation": {
        "order_id": "demo-mes",
        "completed_quantity": "demo-mes",
        "status": "demo-mes",
    },
    "stock": {"quantity": "demo-erp", "unit": "demo-erp"},
}
FRESHNESS_RULES = [
    {"name": "erp orders", "source": "demo-erp", "maximum_age_seconds": 172800},
    {
        "name": "MES WIP",
        "source": "demo-mes",
        "entity_type": "operation",
        "maximum_age_seconds": 86400,
    },
]
AS_OF_STALE = "2026-01-04T00:00:00Z"
AS_OF_MISSING = "2025-12-31T23:59:59Z"
EXAMPLE = "capsule-office"
RUN = {"request_key": "client-replay", "reps": 1, "seed": 42}
ACTION = {"type": "review_schedule"}


def _records() -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
    return [{**row, "site_id": SITE_ID} for row in rows]


def _run_cli(db: Path, authority_file: Path, cutoff: str) -> dict[str, Any]:
    executable = Path(sys.executable).with_name("twinflow")
    if not executable.exists():
        raise RuntimeError("the twinflow CLI must be installed in the active Python environment")
    common = [str(executable), "data"]
    scoped_fixture = db.parent / "site-events.jsonl"
    scoped_fixture.write_text(
        "\n".join(json.dumps(row, separators=(",", ":")) for row in _records()) + "\n",
        encoding="utf-8",
    )
    subprocess.run(  # noqa: S603 - fixed executable and arguments are built from local fixture paths
        [*common, "import", "--db", str(db), str(scoped_fixture)],
        check=True,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    built = subprocess.run(  # noqa: S603 - fixed executable and arguments are built from local fixture paths
        [
            *common,
            "snapshot",
            "--db",
            str(db),
            "--known-at",
            cutoff,
            "--site-id",
            SITE_ID,
            "--freshness-rules",
            str(EXAMPLES / "data" / "freshness-rules.json"),
            "--field-authority",
            str(authority_file),
            "--save",
        ],
        check=True,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    document = json.loads(built.stdout)
    shown = subprocess.run(  # noqa: S603 - fixed executable and arguments are built from local fixture paths
        [*common, "show-snapshot", "--db", str(db), document["snapshot_id"]],
        check=True,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return json.loads(shown.stdout)


def _sdk_replay(client: TwinflowClient, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    client.ingest_events(records)
    documents = []
    for cutoff in (AS_OF_STALE, AS_OF_MISSING):
        saved = client.build_snapshot(
            cutoff,
            FRESHNESS_RULES,
            site_id=SITE_ID,
            authority_revision=AUTHORITY_REVISION,
            field_authority=AUTHORITY,
        )
        documents.append(client.operational_snapshot(saved["snapshot_id"]))
    return documents


def _check_proposal(
    proposal: dict[str, Any], scenario: dict[str, Any], job_id: str, caller: str
) -> None:
    evidence = proposal["proposal"]
    if (
        proposal.get("mode") != "dry_run"
        or proposal.get("created_by") != caller
        or proposal.get("scenario_digest") != scenario["digest"]
        or evidence["scenario_id"] != scenario["id"]
        or evidence["result_id"] != job_id
        or json.loads(evidence["action_json"]) != ACTION
    ):
        raise RuntimeError("Proposal lost its exact decision inputs or caller")


def _sdk_proposal(client: TwinflowClient) -> float:
    start = time.monotonic()
    if client.capabilities().get("production_writeback") is not False:
        raise RuntimeError("SDK did not advertise the dry-run boundary")
    try:
        client.propose("missing-job", ACTION)
    except TwinflowError as exc:
        if exc.status != 404:
            raise
    else:
        raise RuntimeError("SDK accepted a proposal with missing evidence")
    scenario = client.load_example(EXAMPLE)
    job_id = client.evaluate(scenario["id"], **RUN)["id"]
    while time.monotonic() - start < 30:
        job = client.job(job_id)
        if job["status"] == "completed" and job["result"]:
            break
        if job["status"] not in {"queued", "running"}:
            raise RuntimeError(f"SDK evaluation failed: {job['status']}")
        time.sleep(0.05)
    else:
        raise RuntimeError("SDK evaluation timed out")
    if client.evaluate(scenario["id"], **RUN)["id"] != job_id:
        raise RuntimeError("SDK retried evaluation with a new job")
    _check_proposal(client.propose(job_id, ACTION), scenario, job_id, "local")
    return time.monotonic() - start


async def _mcp_proposal(client: mcp.Client) -> float:
    start = time.monotonic()

    async def call(name: str, inputs: dict[str, Any]) -> dict[str, Any]:
        result = await client.call_tool(name, inputs)
        if result.is_error or result.structured_content is None:
            raise RuntimeError(f"MCP {name} failed: {result.content}")
        return result.structured_content

    names = {tool.name for tool in (await client.list_tools()).tools}
    if {"propose_action", "evaluate", "get_job"} - names or names & {
        "approve_action",
        "deliver_action",
    }:
        raise RuntimeError("MCP advertised incorrect action capabilities")
    missing = await client.call_tool("propose_action", {"job_id": "missing-job", "action": ACTION})
    if not missing.is_error:
        raise RuntimeError("MCP accepted a proposal with missing evidence")
    scenario = await call("load_example", {"name": EXAMPLE})
    evaluation = {"scenario_id": scenario["id"], **RUN}
    job_id = (await call("evaluate", evaluation))["id"]
    while time.monotonic() - start < 30:
        job = await call("get_job", {"job_id": job_id})
        if job["status"] == "completed" and job["result"]:
            break
        if job["status"] not in {"queued", "running"}:
            raise RuntimeError(f"MCP evaluation failed: {job['status']}")
        await asyncio.sleep(0.05)
    else:
        raise RuntimeError("MCP evaluation timed out")
    if (await call("evaluate", evaluation))["id"] != job_id:
        raise RuntimeError("MCP retried evaluation with a new job")
    proposal = await call("propose_action", {"job_id": job_id, "action": ACTION})
    _check_proposal(proposal, scenario, job_id, "docs-replay")
    return time.monotonic() - start


async def _mcp_replay(
    workspace: Path, records: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], float]:
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "twinflow.mcp.server",
            "--workspace-root",
            str(workspace),
            "--models-root",
            str(EXAMPLES),
            "--caller-id",
            "docs-replay",
        ],
        cwd=str(ROOT),
    )
    async with mcp.Client(params, cache=None) as client:
        ingested = await client.call_tool("ingest_operational_events", {"records": records})
        if ingested.is_error:
            raise RuntimeError(f"MCP ingest failed: {ingested.content}")
        documents = []
        for cutoff in (AS_OF_STALE, AS_OF_MISSING):
            built = await client.call_tool(
                "build_operational_snapshot",
                {
                    "known_at": cutoff,
                    "site_id": SITE_ID,
                    "authority_revision": AUTHORITY_REVISION,
                    "field_authority": AUTHORITY,
                    "freshness_rules": FRESHNESS_RULES,
                },
            )
            if built.is_error or built.structured_content is None:
                raise RuntimeError(f"MCP snapshot build failed: {built.content}")
            got = await client.call_tool(
                "get_operational_snapshot",
                {"snapshot_id": built.structured_content["snapshot_id"]},
            )
            if got.is_error or got.structured_content is None:
                raise RuntimeError(f"MCP snapshot retrieval failed: {got.content}")
            documents.append(got.structured_content)
        return documents, await _mcp_proposal(client)


def _assert_document(document: dict[str, Any], cutoff: str, status: str) -> None:
    checks = {
        "known-at cutoff": document["known_at"].startswith(cutoff[:19]),
        "site ID": document["site_id"] == SITE_ID,
        "authority revision": document["authority_revision"] == AUTHORITY_REVISION,
        "freshness status": document["freshness"]["status"] == status,
        "readiness": document["freshness"]["ready"] is False,
    }
    failed = [name for name, passed in checks.items() if not passed]
    if failed:
        raise RuntimeError(f"snapshot failed {', '.join(failed)} check(s)")
    if status == "stale":
        if not any(item["status"] == "stale" for item in document["freshness"]["items"]):
            raise RuntimeError("stale snapshot has no stale freshness item")
        if not document["event_identities"] or not document["source_watermarks"]:
            raise RuntimeError("stale snapshot is missing source identity or watermark evidence")
        if not any(entity.get("field_sources") for entity in document["entities"]):
            raise RuntimeError("stale snapshot is missing field source evidence")
        stock = next(entity for entity in document["entities"] if entity["entity_type"] == "stock")
        if stock["values"]["quantity"] != 100:
            raise RuntimeError("stale snapshot has the unexpected stock correction")
        if stock["field_sources"]["quantity"][0] != SITE_ID:
            raise RuntimeError("stock field source is not scoped to the expected site")
    else:
        if not all(item["status"] == "missing" for item in document["freshness"]["items"]):
            raise RuntimeError("missing snapshot does not mark each configured source missing")
        if document["entities"]:
            raise RuntimeError("missing snapshot unexpectedly contains entities")


def main() -> int:
    records = _records()
    with tempfile.TemporaryDirectory(prefix="twinflow-client-replay-") as temporary:
        base = Path(temporary)
        authority_file = base / "field-authority.json"
        authority_file.write_text(
            json.dumps(
                {"authority_revision": AUTHORITY_REVISION, "field_authority": AUTHORITY}, indent=2
            )
            + "\n",
            encoding="utf-8",
        )
        cli_db = base / "cli.sqlite"
        cli_documents = [
            _run_cli(cli_db, authority_file, AS_OF_STALE),
            _run_cli(cli_db, authority_file, AS_OF_MISSING),
        ]
        app = create_app(EXAMPLES, workspace_root=base / "sdk-workspace")
        with TestClient(app) as http:

            def transport(
                method: str, url: str, headers: dict[str, str], body: bytes | None
            ) -> tuple[int, bytes]:
                response = http.request(
                    method,
                    urlsplit(url)._replace(scheme="", netloc="").geturl(),
                    headers=headers,
                    content=body,
                )
                return response.status_code, response.content

            sdk = TwinflowClient("http://testserver", transport=transport)
            sdk_documents = _sdk_replay(sdk, records)
            sdk_seconds = _sdk_proposal(sdk)
        mcp_documents, mcp_seconds = asyncio.run(_mcp_replay(base / "mcp-workspace", records))
        groups = [cli_documents, sdk_documents, mcp_documents]
        for documents in groups:
            _assert_document(documents[0], AS_OF_STALE, "stale")
            _assert_document(documents[1], AS_OF_MISSING, "missing")
        for index in range(2):
            snapshot_ids = {documents[index]["snapshot_id"] for documents in groups}
            if len(snapshot_ids) != 1:
                raise RuntimeError(f"clients produced different snapshot IDs: {snapshot_ids}")
        print("CLI, SDK/REST, and MCP replayed identical stale and missing snapshots.")
        print("Retained source watermarks, event identities, and field sources were verified.")
        print(
            "SDK/REST and MCP rejected missing evidence and retained exact, attributed "
            f"dry-run proposals after one seeded replication each ({sdk_seconds:.2f}s "
            f"SDK/REST, {mcp_seconds:.2f}s MCP)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
