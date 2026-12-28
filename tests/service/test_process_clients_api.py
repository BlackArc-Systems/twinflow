"""Clients, the portfolio and its refresh; the live builder (TF-007 T-310 B.7, T-291)."""

from __future__ import annotations

import json
from pathlib import Path
from threading import Event
from typing import Any

from fastapi.testclient import TestClient
from process_api_helpers import API, FILES, ROOT, canvas_without_client, imported, run, upload, wait
from tests.fakes.process_port import FakeProcessPort

from twinflow.service.app import create_app
from twinflow.service.settings import ServiceSettings


def test_clients_group_projects_by_the_canvas_client(client: TestClient) -> None:
    upload(client)
    upload(client, {**FILES, "acme/process.json": canvas_without_client()}, name="Loose")
    assert client.get(f"{API}/clients").json() == [
        {"id": "acme", "label": "Acme", "projects": 1},
        {"id": "no-client", "label": "No client", "projects": 1},
    ]


def test_portfolio_marks_not_run_then_ran_then_stale(client: TestClient) -> None:
    project = imported(client)
    url = f"{API}/clients/acme/portfolio"
    empty = client.get(url).json()
    assert empty["client"]["missing"] == 1 and empty["client"]["ran"] == 0
    assert empty["processes"][0]["status"] == "not_run"
    assert empty["processes"][0]["project"] == project["id"]

    job = run(client, project["id"], "p1")["jobs"][0]
    wait(client, job["id"])
    ran = client.get(url).json()
    assert ran["client"]["ran"] == 1 and ran["client"]["stale"] == 0
    row = ran["processes"][0]
    assert (row["project"], row["run_id"], row["setup_label"]) == (
        project["id"],
        job["id"],
        "Setup 1",
    )
    assert row["stale"] is None and ran["refresh"] is None
    assert ran["changes"][0]["run_id"] == job["id"]

    setup = f"{API}/projects/{project['id']}/setup"
    client.put(f"{setup}/draft", json={"changes": [{"path": "lanes[setter].people", "value": 3}]})
    client.post(f"{setup}/save", json={"based_on": "c1"})
    stale = client.get(url).json()
    assert stale["client"]["stale"] == 1
    assert stale["processes"][0]["stale"].endswith("This run used Setup 1.")
    assert stale["cautions"][0]["id"] == "out_of_date"

    refreshed = client.post(
        f"{API}/clients/acme/refresh", json={"only": "stale", "request_key": "r1"}
    )
    assert refreshed.status_code == 202, refreshed.text
    jobs = refreshed.json()["jobs"]
    assert len(jobs) == 1 and jobs[0]["config_version"] == "c2"
    assert refreshed.json()["group"].startswith("g-refresh")
    wait(client, jobs[0]["id"])
    assert client.get(url).json()["client"]["stale"] == 0

    assert client.get(f"{API}/clients/nobody/portfolio").status_code == 404
    exported = client.get(f"{API}/clients/acme/portfolio/export")
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/html")
    assert 'filename="acme-portfolio.html"' in exported.headers["content-disposition"]
    page = exported.text
    assert "/*__TWINFLOW_DATA__*/" not in page and '"view":"portfolio"' in page
    assert "<title>Acme: every process</title>" in page
    assert client.get(f"{API}/clients/nobody/portfolio/export").status_code == 404


def test_portfolio_keeps_equal_model_ids_bound_to_each_project(client: TestClient) -> None:
    first = imported(client)
    second = imported(client)
    first_job = wait(client, run(client, first["id"], "first")["jobs"][0]["id"])
    second_job = wait(client, run(client, second["id"], "second")["jobs"][0]["id"])
    expected = {first["id"]: first_job["id"], second["id"]: second_job["id"]}
    local_id = first_job["result"]["about"]["process"]["id"]
    assert second_job["result"]["about"]["process"]["id"] == local_id

    base = f"{API}/projects/{first['id']}/setup"
    client.put(f"{base}/draft", json={"changes": [{"path": "lanes[setter].people", "value": 3}]})
    assert client.post(f"{base}/save", json={"based_on": "c1"}).status_code == 200
    url = f"{API}/clients/acme/portfolio"
    found = client.get(url).json()
    rows = {row["id"]: row for row in found["processes"]}
    assert {row["project"]: row["run_id"] for row in rows.values()} == expected
    assert {row["process_id"] for row in rows.values()} == {local_id}
    assert rows[first["id"]]["stale"] and rows[second["id"]]["stale"] is None
    assert found["totals"]["cost_per_month"] == sum(row["cost_per_month"] for row in rows.values())
    assert {change["process"]: change["run_id"] for change in found["changes"]} == expected
    role = next(role for role in found["roles"] if len(role["by_process"]) == 2)
    assert {source["process"] for source in role["by_process"]} == expected.keys()
    assert {source["resource"] for source in role["by_process"]} == {
        f"{source['process']}:{source['resource_id']}" for source in role["by_process"]
    }
    assert len({source["resource_id"] for source in role["by_process"]}) == 1
    as_html = client.get(f"{url}/export")
    exported = json.loads(as_html.text.split('id="twinflow-data">', 1)[1].split("</script>", 1)[0])
    assert exported["processes"] == found["processes"]
    assert exported["changes"] == found["changes"]
    assert exported["roles"] == found["roles"]
    assert client.get(f"{API}/jobs/{first_job['id']}").json()["result"] == first_job["result"]


def test_scoped_history_filters_before_pagination_and_keeps_exact_evidence(
    client: TestClient,
) -> None:
    first = imported(client)
    second = imported(client)
    other = imported(client, {**FILES, "acme/process.json": canvas_without_client()})
    first_id = wait(client, run(client, first["id"], "one")["jobs"][0]["id"])["id"]
    second_id = wait(client, run(client, second["id"], "two")["jobs"][0]["id"])["id"]
    other_id = wait(client, run(client, other["id"], "three")["jobs"][0]["id"])["id"]
    roles = client.get(f"{API}/clients/acme/portfolio").json()["roles"]
    url = f"{API}/jobs"
    scope = {"client": "acme", "role": roles[0]["id"], "limit": 1, "summary": True}

    page = client.get(url, params=scope)
    assert page.status_code == 200, page.text
    assert [job["id"] for job in page.json()] == [second_id]
    assert page.json()[0]["result"] is None
    # A newer matching run must not move an operator's existing cursor page.
    newest_id = wait(client, run(client, second["id"], "later")["jobs"][0]["id"])["id"]
    assert client.get(url, params=scope).json()[0]["id"] == newest_id
    older = client.get(url, params={**scope, "before": page.headers["X-Next-Cursor"]})
    assert [job["id"] for job in older.json()] == [first_id]
    assert "X-Next-Cursor" not in older.headers
    assert client.get(f"{url}/{first_id}").json()["result"]["scenarios"]
    assert [job["id"] for job in client.get(url, params={"client": "no-client"}).json()] == [
        other_id
    ]
    assert client.get(url, params={**scope, "role": "role:unrecorded"}).json() == []
    assert client.get(url, params={**scope, "before": "9999999999999999999"}).status_code == 422
    assert client.get(url, params={**scope, "project": other["id"]}).json() == []
    facets = client.get(f"{url}/facets", params=scope).json()
    assert {project["id"] for project in facets["projects"]} == {first["id"], second["id"]}


def test_client_refresh_replays_accepted_and_refused_children(tmp_path: Path) -> None:
    release = Event()

    class BlockingPort(FakeProcessPort):
        def run_project(self, folder: Path, **options: Any) -> dict[str, Any]:
            assert release.wait(10)
            return super().run_project(folder, **options)

    app = create_app(
        ROOT / "examples",
        workspace_root=tmp_path,
        process_port=BlockingPort(),
        settings=ServiceSettings(max_active_jobs=1),
    )
    with TestClient(app) as client:
        try:
            queued_out = imported(client)
            accepted = imported(client)
            blocked = upload(client)
            url = f"{API}/clients/acme/refresh"
            request = {"only": "missing", "request_key": "same-refresh"}
            reply = client.post(url, json=request)
            assert reply.status_code == 202, reply.text
            partial = reply.json()
            assert [job["project_id"] for job in partial["jobs"]] == [accepted["id"]]
            refusals = {row["project"]: row["detail"] for row in partial["refused"]}
            assert "queue is full" in refusals[queued_out["id"]]
            assert "Import the project first" in refusals[blocked["id"]]
        finally:
            release.set()
        job = wait(client, partial["jobs"][0]["id"])
        replay = client.post(url, json=request).json()
        assert replay["group"] == partial["group"]
        assert [found["id"] for found in replay["jobs"]] == [job["id"]]
        assert replay["refused"] == partial["refused"]
        assert len(client.get(f"{API}/jobs").json()) == 1
        assert client.post(url, json={**request, "only": "all"}).status_code == 409


def test_live_meta_and_a_live_run_capped_at_20(client: TestClient) -> None:
    project = imported(client)
    base = f"{API}/projects/{project['id']}/live"
    meta = client.get(f"{base}/meta")
    assert meta.status_code == 200 and meta.json()["max_runs"] == 20
    started = client.post(
        base,
        json={
            "label": "My mix 1",
            "based_on": "L1",
            "assign": {"invoice": "overseas_team"},
            "runs": 50,
            "seed": 3,
        },
    )
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["request"] == "live" and job["reps"] == 20
    done = wait(client, job["id"])
    assert done["status"] == "completed"
    assert done["result"]["runs"] == 20 and "scenario" in done["result"]
    assert client.get(f"{API}/projects/missing/live/meta").status_code == 404
