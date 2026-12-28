"""Compatibility view for local example jobs over the workspace worker queue."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from typing import Any

from twinflow.application.workspace import Workspace

_EXAMPLE_SURFACE = "example"
_STATUSES = {"queued": "running", "running": "running", "cancel_requested": "running"}


def _view(job: dict[str, Any]) -> dict[str, Any]:
    status = job["status"]
    return {
        "id": job["id"],
        "kind": job["example_kind"],
        "status": "done" if status == "completed" else _STATUSES.get(status, "error"),
        "result": job["result"],
        "error": job["error"],
    }


class JobStore:
    """Retain the example API response without owning workers or storing job state."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        work: Callable[[Callable[[], bool]], dict[str, Any]],
        correlation_id: str | None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        fingerprint = hashlib.sha256(
            json.dumps([kind, payload], sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        proposed = {
            "id": job_id,
            "surface": _EXAMPLE_SURFACE,
            "example_kind": kind,
            "scenario_id": None,
            "status": "queued",
            "created_at": self.workspace.now(),
            "reps": payload["reps"],
            "seed": payload.get("seed", 0),
            "result": None,
            "error": None,
            "correlation_id": correlation_id,
        }
        return _view(
            self.workspace.submit_work(
                f"example:{job_id}",
                fingerprint,
                proposed,
                lambda _, cancelled: work(cancelled),
                f"example_{kind}",
            )
        )

    def get(self, job_id: str) -> dict[str, Any] | None:
        try:
            row = self.workspace.repository.get("jobs", job_id)
        except KeyError:
            return None
        return _view(row) if row.get("surface") == _EXAMPLE_SURFACE else None

    def list(self) -> list[dict[str, Any]]:
        rows, cursor = self.workspace.repository.page(
            "jobs", filters=[(("$.surface",), None, _EXAMPLE_SURFACE)], limit=1000
        )
        while cursor is not None:
            page, cursor = self.workspace.repository.page(
                "jobs",
                filters=[(("$.surface",), None, _EXAMPLE_SURFACE)],
                limit=1000,
                before=cursor,
            )
            rows.extend(page)
        return [_view(row) for row in reversed(rows)]
