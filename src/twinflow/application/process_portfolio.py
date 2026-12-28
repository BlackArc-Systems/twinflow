"""Clients and their portfolio in the workspace (TF-007 T-310, API-NEEDS B.7, D-192).

A client is the canvas `client` of its projects ("No client" when it is not set). Its
portfolio is built from the newest finished improve run of each project through the port's
`build_portfolio` (DATA-CONTRACT.md section 3), then marked with what the workspace knows: which
run each row came from, which rows are out of date because the setup changed after the run,
and which projects have no improve run yet.
"""

from __future__ import annotations

import builtins
import hashlib
import json
from typing import Any

from twinflow.application.process_port import ProcessCaller, ProcessUnavailable
from twinflow.application.process_projects import ProcessProjects
from twinflow.application.process_runs import ProcessRuns, RunBlocked, RunRefused, as_dict
from twinflow.application.process_store import ProcessStore, slug
from twinflow.application.repository import WorkspaceRepository

NO_CLIENT = {"id": "no-client", "label": "No client"}
ONLY = ("stale", "missing", "all")
_REFRESH_KIND = "process_refreshes"


def _plural(count: int, word: str) -> str:
    return (
        f"{count} {word}"
        if count == 1
        else f"{count} {word}es"
        if word.endswith("s")
        else f"{count} {word}s"
    )


def _portfolio_input(project_id: str, result: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Give the rollup scoped identities without changing the underlying run record."""
    about = as_dict(result.get("about"))
    process = as_dict(about.get("process"))
    local_id = str(process.get("id", project_id))
    scenarios = result.get("scenarios", [])
    if scenarios and scenarios[0].get("status") == "ok":
        baseline = scenarios[0]
        resources = [
            {**row, "id": f"{project_id}:{row['id']}", "source_resource_id": row["id"]}
            for row in baseline.get("resources", [])
        ]
        scenarios = [{**baseline, "resources": resources}, *scenarios[1:]]
    return local_id, {
        **result,
        "about": {**about, "process": {**process, "id": project_id}},
        "scenarios": scenarios,
    }


class ProcessPortfolio:
    """`GET /clients`, the portfolio of one client, and its refresh."""

    def __init__(
        self,
        projects: ProcessProjects,
        store: ProcessStore,
        caller: ProcessCaller,
        runs: ProcessRuns,
        repository: WorkspaceRepository,
    ) -> None:
        self.projects = projects
        self.store = store
        self.caller = caller
        self.runs = runs
        self.repository = repository

    def _client(self, project_id: str) -> dict[str, str]:
        found = self.projects.check(project_id).get("client")
        if not isinstance(found, dict) or not found.get("label"):
            return dict(NO_CLIENT)
        return {"id": str(found.get("id") or slug(found["label"])), "label": str(found["label"])}

    def _process_ids(self) -> builtins.list[str]:
        projects: builtins.list[str] = []
        cursor = None
        while True:
            rows, cursor = self.repository.page("projects", before=cursor, limit=1000)
            projects.extend(row["id"] for row in rows if self.projects.is_process(row["id"]))
            if cursor is None:
                return projects

    def history_projects(self, client_id: str) -> builtins.list[str]:
        """Current portfolio membership used by scoped history and its facets."""
        return [
            project for project in self._process_ids() if self._client(project)["id"] == client_id
        ]

    def clients(self) -> builtins.list[dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for project_id in self._process_ids():
            client = self._client(project_id)
            entry = found.setdefault(client["id"], {**client, "projects": 0})
            entry["projects"] += 1
        return sorted(found.values(), key=lambda c: (c["id"] == NO_CLIENT["id"], c["label"]))

    def _members(self, client_id: str) -> tuple[dict[str, str], builtins.list[str]]:
        members = self.history_projects(client_id)
        if not members:
            raise KeyError(client_id)
        return self._client(members[0]), members

    def _newest_improve(self, project_id: str) -> dict[str, Any] | None:
        rows, _ = self.repository.page(
            "jobs",
            filters=[
                (("$.project_id",), None, project_id),
                (("$.request",), None, "improve"),
                (("$.status",), None, "completed"),
            ],
            limit=1,
        )
        return rows[0] if rows else None

    def _stale(self, project_id: str, job: dict[str, Any]) -> str | None:
        newest = self.store.newest(project_id)
        if newest is None or job.get("config_version") in (None, newest["version"]):
            return None
        try:
            used = self.store.version(project_id, job["config_version"])["label"]
        except KeyError:
            used = "an older setup"
        return f"The setup changed on {newest['saved_at'][:10]}. This run used {used}."

    def portfolio(self, client_id: str) -> dict[str, Any]:
        """The client's portfolio with the workspace fields of B.7."""
        client, members = self._members(client_id)
        runs = {p: self._newest_improve(p) for p in members}
        scoped = {
            project_id: _portfolio_input(project_id, job["result"])
            for project_id, job in runs.items()
            if job is not None
        }
        doc = self._build(client["label"], [result for _, result in scoped.values()])
        stale = {p: self._stale(p, j) for p, j in runs.items() if j is not None}
        for row in doc.get("processes", []):
            project = row["id"]
            job = runs.get(project)
            row.update(self._row_fields(project, job, stale.get(project)))
            if project in scoped:
                row["process_id"] = scoped[project][0]
        for change in doc.get("changes", []):
            project = change["process"]
            job = runs.get(project)
            if job is not None:
                change["id"] = f"{project}:{job['id']}"
                change["process_id"] = scoped[project][0]
                change["run_id"] = job["id"]
            change["stale"] = bool(stale.get(project))
        missing = [p for p, j in runs.items() if j is None]
        doc.setdefault("processes", [])
        doc["processes"] += [self._not_run(p) for p in missing]
        stale_count = sum(1 for reason in stale.values() if reason)
        doc["client"] = {
            **client,
            "projects": len(members),
            "ran": len(scoped),
            "failed": sum(1 for r in doc["processes"] if r.get("status") == "failed"),
            "stale": stale_count,
            "missing": len(missing),
            "made_from": "The newest improve run of each process.",
        }
        doc["refresh"] = self._refresh_state(members)
        if stale_count:
            doc["cautions"] = [self._out_of_date(stale_count), *doc.get("cautions", [])]
        return doc

    def export(self, client_id: str) -> tuple[str, str]:
        """The offline portfolio page: the file name and the HTML the CLI writer makes."""
        doc = self.portfolio(client_id)
        try:
            from twinflow.process.report import render
        except ImportError as exc:
            raise ProcessUnavailable("The offline portfolio page is not in this build.") from exc
        page = {k: v for k, v in doc.items() if k != "refresh"}  # live job state stays here
        return f"{doc['client']['id']}-portfolio.html", render(page)

    def _build(self, label: str, results: builtins.list[dict[str, Any]]) -> dict[str, Any]:
        if results:
            try:
                return self.caller.build_portfolio(label, results)
            except (ValueError, KeyError, TypeError, RuntimeError) as exc:
                empty = self._empty(label)
                empty["cautions"] = [
                    {
                        "id": "not_added",
                        "tone": "warn",
                        "title": "The processes could not be added up.",
                        "body": f"{exc}",
                        "section": "details",
                    }
                ]
                return empty
        return self._empty(label)

    @staticmethod
    def _empty(label: str) -> dict[str, Any]:
        return {
            "view": "portfolio",
            "schema_version": 1,
            "about": {
                "client": label,
                "status": "incomplete",
                "processes_found": 0,
                "processes_run": 0,
            },
            "totals": None,
            "headline": "No process has an improve run yet.",
            "sentence": "Run an improve run on each process to see them added up.",
            "buckets": [],
            "processes": [],
            "roles": [],
            "changes": [],
            "cautions": [],
            "takeaways": {},
            "warnings": [],
            "problems": [],
        }

    def _row_fields(
        self, project_id: str | None, job: dict[str, Any] | None, stale: str | None
    ) -> dict[str, Any]:
        label = None
        if project_id and job and job.get("config_version"):
            try:
                label = self.store.version(project_id, job["config_version"])["label"]
            except KeyError:
                label = None
        return {
            "project": project_id,
            "run_id": job["id"] if job else None,
            "run_at": job.get("finished_at") or job.get("created_at") if job else None,
            "setup_label": label,
            "stale": stale,
        }

    def _not_run(self, project_id: str) -> dict[str, Any]:
        view = self.projects.view(project_id)
        newest = self.store.newest(project_id)
        return {
            "id": project_id,
            "label": view["label"],
            "unit": view["unit"],
            "kind": "office",
            "status": "not_run",
            "project": project_id,
            "run_id": None,
            "run_at": None,
            "setup_label": newest["label"] if newest else None,
            "stale": None,
            "report_href": None,
        }

    @staticmethod
    def _out_of_date(count: int) -> dict[str, str]:
        return {
            "id": "out_of_date",
            "tone": "warn",
            "title": f"{_plural(count, 'process')} changed after "
            f"{'its' if count == 1 else 'their'} run.",
            "body": "Their numbers are from an older setup. "
            "Refresh them to bring the totals up to date.",
            "section": "details",
        }

    def _refresh_state(self, members: builtins.list[str]) -> dict[str, int] | None:
        groups: dict[str, list[dict[str, Any]]] = {}
        for project_id in members:
            rows, _ = self.repository.page(
                "jobs",
                filters=[(("$.project_id",), None, project_id), (("$.request",), None, "improve")],
                limit=20,
            )
            for job in rows:
                if job.get("group", "") and str(job["group"]).startswith("g-refresh"):
                    groups.setdefault(job["group"], []).append(job)
        active_statuses = {"queued", "running", "cancel_requested"}
        active = [
            jobs
            for jobs in groups.values()
            if any(job["status"] in active_statuses for job in jobs)
        ]
        if not active:
            return None
        jobs = active[0]
        done = sum(1 for job in jobs if job["status"] not in active_statuses)
        return {"done": done, "of": len(jobs)}

    def refresh(self, client_id: str, only: str, request_key: str) -> dict[str, Any]:
        """Keep a durable selection and return the outcome for every selected project."""
        if only not in ONLY:
            raise RunRefused("Refresh only stale, missing or all processes.")
        digest = hashlib.sha256(json.dumps([client_id, request_key]).encode()).hexdigest()
        group = f"g-refresh-{digest[:24]}"
        with self.store.lock():
            try:
                refresh = self.repository.get(_REFRESH_KIND, group)
            except KeyError:
                refresh = {
                    "id": group,
                    "only": only,
                    "projects": self._refresh_projects(client_id, only),
                    "outcomes": {},
                }
                self.repository.create(_REFRESH_KIND, group, refresh)
            if refresh["only"] != only:
                raise RunBlocked("Request key was used with different refresh inputs")
            outcomes = refresh["outcomes"]
            for project in refresh["projects"]:
                project_id = project["id"]
                if project_id not in outcomes:
                    outcomes[project_id] = self._refresh_project(project, group, request_key)
                    self.repository.update(_REFRESH_KIND, group, refresh)
        jobs = [
            self.runs.describe(self.repository.get("jobs", job_id), detail=True)
            for outcome in outcomes.values()
            for job_id in outcome.get("job_ids", [])
        ]
        refused = [outcome["refused"] for outcome in outcomes.values() if "refused" in outcome]
        return {"group": group, "jobs": jobs, "refused": refused}

    def _refresh_projects(self, client_id: str, only: str) -> list[dict[str, Any]]:
        _, members = self._members(client_id)
        selected = []
        for project_id in members:
            job = self._newest_improve(project_id)
            pick = (
                only == "all"
                or (only == "missing" and job is None)
                or (only == "stale" and (job is None or self._stale(project_id, job) is not None))
            )
            if not pick:
                continue
            view = self.projects.view(project_id)
            suggested = view.get("suggested") or {}
            selected.append(
                {
                    "id": project_id,
                    "label": view["label"],
                    "settings": {
                        "runs": suggested.get("runs", 30),
                        "seed": suggested.get("seed", 7),
                    },
                }
            )
        return selected

    def _refresh_project(
        self, project: dict[str, Any], group: str, request_key: str
    ) -> dict[str, Any]:
        project_id = project["id"]
        try:
            submitted = self.runs.submit(
                project_id,
                {
                    "request": "improve",
                    "state": None,
                    "whatifs": [None],
                    "settings": project["settings"],
                    "request_key": f"{request_key}:{project_id}",
                },
                group=group,
            )
        except (ValueError, ProcessUnavailable) as exc:
            detail = str(exc)
        except KeyError:
            detail = "The project or one of its inputs is unavailable."
        else:
            return {"job_ids": [job["id"] for job in submitted["jobs"]]}
        return {"refused": {"project": project_id, "label": project["label"], "detail": detail}}
