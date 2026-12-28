from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from twinflow.process import simulate as simulation
from twinflow.process.compile import compile_process
from twinflow.process.overlay import load_overlay

FIXTURE = Path(__file__).parent / "fixtures" / "project"


def test_cached_process_engine_does_not_reuse_run_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    serial = tmp_path / "serial"
    parallel = tmp_path / "parallel"
    for folder, workers in [(serial, 1), (parallel, 2)]:
        folder.mkdir()
        (folder / "process-defaults.yaml").write_text(
            f"compile: {{workers: {workers}, parallel_min_jobs: 0}}\n", encoding="utf-8"
        )
    monkeypatch.setattr(simulation.tempfile, "tempdir", str(tmp_path))
    canvas, overlay = load_overlay(FIXTURE / "twin.yaml")
    low = replace(canvas, economics=replace(canvas.economics, jobs_per_month=1.0))
    high = replace(canvas, economics=replace(canvas.economics, jobs_per_month=100.0))
    assert compile_process(low, overlay).model == compile_process(high, overlay).model

    def run(rate: float, project_dir: Path = serial) -> simulation.ScenarioRun:
        chosen = low if rate == 1.0 else high
        result = simulation.simulate(
            chosen,
            overlay,
            replications=2,
            seed=7,
            warmup_days=0,
            horizon_days=4,
            project_dir=project_dir,
        )
        assert result.canvas.economics.jobs_per_month == rate
        return result

    simulation._driver_for.cache_clear()
    cold_low = run(1.0)
    warm_high = run(100.0)
    assert simulation._driver_for.cache_info().currsize == 1
    assert len(cold_low.jobs) < len(warm_high.jobs)

    simulation._driver_for.cache_clear()
    cold_high = run(100.0)
    warm_low = run(1.0)
    assert cold_high == warm_high
    assert cold_low == warm_low

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert tuple(executor.map(run, [1.0, 100.0])) == (cold_low, cold_high)
    assert run(1.0, parallel) == cold_low
    assert run(100.0, parallel) == cold_high
    assert not list(tmp_path.glob("twinflow-process-*"))
