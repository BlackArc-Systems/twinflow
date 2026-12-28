from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

import pytest

from twinflow.application._planning_models import PlanningError, PlanningTimeout
from twinflow.application._planning_runner import SolveRunner


def test_response_deadline_is_distinct_from_worker_exit() -> None:
    release = Event()
    entered = Event()
    runner = SolveRunner(max_workers=1, grace_seconds=0)

    def blocked() -> int:
        entered.set()
        assert release.wait(5)
        return 1

    try:
        with pytest.raises(PlanningTimeout):
            runner.run(blocked, 0.1)
        assert entered.is_set()
        assert runner.worker_status()["running_after_timeout"] == 1

        queued_started = Event()
        with pytest.raises(PlanningTimeout):
            runner.run(queued_started.set, 0.01)
        assert not queued_started.is_set()
        assert runner.worker_status()["canceled_before_start"] == 1

        with ThreadPoolExecutor() as callers:
            queued = callers.submit(runner.run, lambda: 2, 3)
            try:
                end = monotonic() + 2
                while runner.worker_status()["queued"] == 0 and monotonic() < end:
                    sleep(0.01)
                assert runner.worker_status()["queued"] == 1
                with pytest.raises(PlanningError) as exc:
                    runner.run(lambda: 3, 1)
                assert exc.value.code == "rate_limited"
            finally:
                release.set()
            assert queued.result(timeout=3) == 2

        stats = runner.worker_status()
        assert stats["response_timeouts"] == 2
        assert stats["running_after_timeout"] == 0
        assert stats["refused"] == 1
    finally:
        release.set()
        runner.close()
