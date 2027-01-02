"""Sources the live loop reads in the background, so one that stops answering never holds the snapshot.

The live loop publishes a snapshot on a fixed cadence. Each source it reads (a pipeline, the
platform probes, a datastore, the jobs) is a ``Reading``: a cycle starts the source's read unless
one is still in flight, waits for it no later than the cycle's deadline, and otherwise publishes
the source's last answer together with how long the source has gone without one.

A read is never cancelled for being slow. The datastore clients retry a lost connection for
minutes; abandoning each attempt at the deadline would only start the same attempt again. At most
one read per source is in flight, so a silent source costs one waiting task, not one per cycle.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING

from dashboard.datastore_errors import loggable_detail
from dashboard.outage_log import OutageLog


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable


logger = logging.getLogger(__name__)


class Reading[T]:
    """One source's newest answer, read by at most one background task at a time."""

    def __init__(self, name: str, read: Callable[[], Awaitable[T]], clock: Callable[[], float] = time.monotonic) -> None:
        """Read the source with ``read``; ``clock`` is monotonic seconds."""
        self.name = name
        self._read = read
        self._clock = clock
        self._task: asyncio.Task[T] | None = None
        self.value: T | None = None
        self.answered = False
        self.answered_at: float | None = None
        self._waiting_since: float | None = None
        # A source that keeps failing is logged when it starts, changes cause, recovers, and as a counted reminder.
        self._outages = OutageLog(logger)

    @property
    def in_flight(self) -> asyncio.Task[T] | None:
        """The read still waiting for its answer, if any."""
        return self._task

    def start(self) -> None:
        """Ask the source again, unless the last question is still unanswered."""
        if self._task is not None:
            return
        if self._waiting_since is None:
            self._waiting_since = self._clock()
        self._task = asyncio.create_task(self._ask(), name=f"reading:{self.name}")

    async def _ask(self) -> T:
        return await self._read()

    def settle(self) -> None:
        """Take the in-flight read's answer if it has arrived.

        A read that raised is no answer: the source keeps its last value and its silence keeps growing.
        """
        task = self._task
        if task is None or not task.done():
            return
        self._task = None
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self._outages.failed(f"Reading {self.name}", type(error).__name__, loggable_detail(error) or None)
            return
        self._outages.recovered(f"Reading {self.name}")
        self.value = task.result()
        self.answered = True
        self.answered_at = self._clock()
        self._waiting_since = None

    def silent_for(self) -> float:
        """Seconds since the source was first asked without answering; 0 when its last read answered."""
        return 0.0 if self._waiting_since is None else max(self._clock() - self._waiting_since, 0.0)

    async def close(self) -> None:
        """Abandon the in-flight read, on shutdown."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def read_until(readings: Iterable[Reading], deadline: float, clock: Callable[[], float] = time.monotonic) -> None:
    """Start every reading's read and wait for the answers until ``deadline`` (monotonic seconds), never longer.

    Whatever has not answered by then stays in flight for a later cycle.
    """
    readings = list(readings)
    for reading in readings:
        reading.start()
    pending = {reading.in_flight for reading in readings if reading.in_flight is not None}
    if pending:
        await asyncio.wait(pending, timeout=max(deadline - clock(), 0.0))
    for reading in readings:
        reading.settle()
