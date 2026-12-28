"""Bounded solve execution for the planning service (COMP-117, REQ-169, D-120).

Solves run on a fixed-size thread pool. The caller waits at most budget + grace seconds;
past that it gets `PlanningTimeout` and stops waiting. A running solver thread cannot be
killed, so its worker is released when the solver returns (TF-003 honors its budget); a
solve still queued behind busy workers is cancelled instead.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, TypeVar

from twinflow.application._planning_models import PlanningError, PlanningTimeout

T = TypeVar("T")

log = logging.getLogger(__name__)


class SolveRunner:
    """Bound admission and distinguish caller waits from active solve workers."""

    def __init__(self, *, max_workers: int, grace_seconds: float) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        if not math.isfinite(grace_seconds) or grace_seconds < 0:
            raise ValueError("timeout_grace_seconds must be finite and 0 or more")
        self._max_workers = max_workers
        self._grace_seconds = grace_seconds
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="twinflow-plan")
        self._lock = threading.Lock()
        self._closed = False
        self._pending: dict[Future[Any], float] = {}
        self._after_timeout: set[Future[Any]] = set()
        self._timeouts = 0
        self._refused = 0
        self._finished_count = 0
        self._canceled_before_start = 0
        self._last_finished_seconds: float | None = None

    def run(self, solve: Callable[[], T], budget_seconds: float) -> T:
        """`solve()`'s result, or `PlanningTimeout` after budget + grace seconds."""
        with self._lock:
            if self._closed or len(self._pending) >= 2 * self._max_workers:
                self._refused += 1
                raise PlanningError(
                    "The planning queue is unavailable; retry later", code="rate_limited"
                )
            future = self._pool.submit(solve)
            self._pending[future] = time.monotonic()
        future.add_done_callback(self._finished)
        try:
            return future.result(timeout=budget_seconds + self._grace_seconds)
        except TimeoutError as exc:
            if future.done() and not future.cancelled() and future.exception() is exc:
                raise
            with self._lock:
                self._timeouts += 1
                if not future.done():
                    self._after_timeout.add(future)
            canceled = future.cancel()
            log.warning(
                "Planning caller deadline elapsed budget_seconds=%.3f grace_seconds=%.3f "
                "queued_work_canceled=%s worker_running=%s",
                budget_seconds,
                self._grace_seconds,
                canceled,
                future.running(),
            )
            raise PlanningTimeout("The solver did not finish within its time budget") from None

    def _finished(self, future: Future[Any]) -> None:
        with self._lock:
            submitted = self._pending.pop(future)
            elapsed = time.monotonic() - submitted
            after_timeout = future in self._after_timeout
            self._after_timeout.discard(future)
            if future.cancelled():
                self._canceled_before_start += 1
            else:
                self._finished_count += 1
                self._last_finished_seconds = round(elapsed, 3)
        if after_timeout and not future.cancelled():
            log.info("Planning worker exited after caller deadline elapsed_seconds=%.3f", elapsed)

    def worker_status(self) -> dict[str, int | float | bool | None]:
        with self._lock:
            running = sum(future.running() for future in self._pending)
            queued = sum(not future.running() and not future.done() for future in self._pending)
            return {
                "accepting": not self._closed,
                "capacity": self._max_workers,
                "running": running,
                "queued": queued,
                "running_after_timeout": sum(future.running() for future in self._after_timeout),
                "response_timeouts": self._timeouts,
                "refused": self._refused,
                "finished": self._finished_count,
                "canceled_before_start": self._canceled_before_start,
                "last_finished_seconds": self._last_finished_seconds,
                "timeout_grace_seconds": self._grace_seconds,
            }

    def close(self) -> None:
        """Stop accepting solves; queued ones are cancelled, running ones are not waited for."""
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
