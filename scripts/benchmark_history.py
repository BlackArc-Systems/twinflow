"""Measure the local history API with repeatable generated evidence sizes."""

from __future__ import annotations

import argparse
import json
import logging
import platform
import resource
import statistics
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient

from twinflow.application.repository import WorkspaceRepository
from twinflow.service.app import create_app

HISTORY = "/api/workspace/jobs"
PROJECT = "0" * 32
OTHER_PROJECT = "1" * 32


def seed(root: Path, rows: int, evidence_bytes: int) -> None:
    """Create deterministic completed records without counting fixture creation as API time."""
    repository = WorkspaceRepository(root)
    evidence = "e" * evidence_bytes
    for number in range(rows):
        job = {
            "id": f"run-{number}",
            "project_id": PROJECT if number % 2 else OTHER_PROJECT,
            "scenario_id": None,
            "domain": "manufacturing",
            "request": "analysis",
            "status": "completed",
            "created_at": "2026-01-01T00:00:00+00:00",
            "reps": 1,
            "seed": number,
            "result": {"headline": "Generated result", "evidence": evidence},
            "error": None,
        }
        repository.create("jobs", job["id"], job)


def measure(client: TestClient, url: str, samples: int, concurrency: int) -> dict[str, object]:
    def call(_: int) -> tuple[float, int]:
        started = perf_counter()
        response = client.get(url)
        elapsed_ms = (perf_counter() - started) * 1000
        response.raise_for_status()
        return elapsed_ms, len(response.content)

    with ThreadPoolExecutor(max_workers=concurrency) as workers:
        results = list(workers.map(call, range(samples)))
    durations = [duration for duration, _ in results]
    return {
        "p50_ms": round(statistics.median(durations), 3),
        "p95_ms": round(statistics.quantiles(durations, n=20, method="inclusive")[18], 3),
        "mean_response_bytes": int(statistics.fmean(length for _, length in results)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, nargs="+", default=[100, 1000, 10000])
    parser.add_argument("--samples", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--evidence-bytes", type=int, default=8192)
    args = parser.parse_args()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if (
        any(not 4 <= count <= 10000 for count in args.rows)
        or not 2 <= args.samples <= 30
        or not 1 <= args.concurrency <= args.samples
        or not 1 <= args.evidence_bytes <= 65536
    ):
        parser.error(
            "Choose 4–10000 rows, 2–30 samples, valid concurrency, and 1–65536 evidence bytes"
        )
    results = []
    for rows in args.rows:
        with tempfile.TemporaryDirectory(prefix="twinflow-history-benchmark-") as temporary:
            root = Path(temporary)
            seed(root, rows, args.evidence_bytes)
            with TestClient(create_app(root, workspace_root=root)) as client:
                listing = f"{HISTORY}?summary=true&limit=1&project={PROJECT}"
                warm = client.get(listing)
                warm.raise_for_status()
                cursor = warm.headers["X-Next-Cursor"]
                urls = {
                    "summary": f"{HISTORY}?summary=true&limit=50",
                    "scoped_page": f"{listing}&before={cursor}",
                    "exact_detail": f"{HISTORY}/run-{rows - 1}",
                }
                results.append(
                    {
                        "rows": rows,
                        **{
                            name: measure(client, url, args.samples, args.concurrency)
                            for name, url in urls.items()
                        },
                    }
                )
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "samples_per_path": args.samples,
                "concurrency": args.concurrency,
                "evidence_bytes_per_record": args.evidence_bytes,
                "peak_process_rss_bytes": rss if sys.platform == "darwin" else rss * 1024,
                "results": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
