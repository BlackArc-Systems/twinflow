"""Working time of one center in whole seconds.

Closed time is squeezed out: work position `w` is the number of open seconds since the
calendar began. On that axis a job is one plain interval `[w, w + seconds)`, however many
nights it crosses, so placing work and finding gaps is integer addition.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from itertools import accumulate


class WorkingTime:
    """Open windows `(opens, closes)` in clock seconds: sorted, not overlapping, not empty."""

    def __init__(self, windows: Sequence[tuple[int, int]]) -> None:
        self._windows = windows
        self._opens = [opens for opens, _ in windows]
        # _before[i] is the work position at which window i opens; the last entry is the total.
        self._before = [0, *accumulate(closes - opens for opens, closes in windows)]

    @property
    def total(self) -> int:
        return self._before[-1]

    def position(self, clock: int) -> int:
        """Open seconds before `clock`."""
        index = bisect_right(self._opens, clock) - 1
        if index < 0:
            return 0
        opens, closes = self._windows[index]
        return self._before[index] + min(clock, closes) - opens

    def start_clock(self, position: int) -> int | None:
        """Clock time at which work from `position` begins; None past the calendar's end.

        A position on a boundary begins when the next window opens.
        """
        if position >= self.total:
            return None
        index = bisect_right(self._before, position) - 1
        return self._opens[index] + position - self._before[index]

    def finish_clock(self, position: int) -> int | None:
        """Clock time at which work up to `position` (above 0) ends; None past the end.

        A position on a boundary ends when the earlier window closes.
        """
        if position > self.total:
            return None
        index = bisect_left(self._before, position) - 1
        return self._opens[index] + position - self._before[index]

    def from_clock(self, clock: int) -> WorkingTime:
        """The same calendar with everything before `clock` closed."""
        return WorkingTime(
            [(max(opens, clock), closes) for opens, closes in self._windows if closes > clock]
        )

    def reversed(self) -> WorkingTime:
        """The calendar with time running backward: clock `t` becomes `-t`."""
        return WorkingTime([(-closes, -opens) for opens, closes in reversed(self._windows)])
