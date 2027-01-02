"""One log line per change in a dependency's state, not one per retry.

With a dependency down, every poll fails again and every client retries, so the same few lines were
written about 160 times a minute. ``OutageLog`` writes a failure once, again when its cause changes,
once on recovery, and as a reminder with a count at most once per ``REMINDER_SECONDS``, so a long
outage stays visible without the flood. ``RepeatFilter`` does the same for a library's own retry
lines. Neither touches the metrics: every failed poll is still counted where it is recorded.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final


if TYPE_CHECKING:
    from collections.abc import Callable


REMINDER_SECONDS: Final = 60.0

_DIGITS = re.compile(r"\d+(?:\.\d+)?")


@dataclass
class _Outage:
    cause: str
    started: float
    last_logged: float
    failures: int = 1
    unlogged: int = 0


class OutageLog:
    """Logs each dependency's failures by state change; ``key`` names the dependency."""

    def __init__(self, logger: logging.Logger, clock: Callable[[], float] = time.monotonic, reminder_seconds: float = REMINDER_SECONDS) -> None:
        """Write to ``logger``; ``clock`` is monotonic seconds."""
        self._logger = logger
        self._clock = clock
        self._reminder = reminder_seconds
        self._open: dict[str, _Outage] = {}

    def failed(self, key: str, cause: str, detail: str | None = None) -> None:
        """Note one failure of ``key``; ``cause`` is the stable kind, ``detail`` the raw text for the log."""
        now = self._clock()
        outage = self._open.get(key)
        text = f"{cause}: {detail}" if detail else cause
        if outage is None:
            self._open[key] = _Outage(cause=cause, started=now, last_logged=now)
            self._logger.warning("⚠️ %s is failing: %s", key, text)
            return
        outage.failures += 1
        if cause != outage.cause:
            outage.cause = cause
            outage.last_logged = now
            outage.unlogged = 0
            self._logger.warning("⚠️ %s is failing differently now: %s", key, text)
        elif now - outage.last_logged >= self._reminder:
            self._logger.warning("⚠️ %s is still failing after %.0f s (%d failures so far): %s", key, now - outage.started, outage.failures, text)
            outage.last_logged = now
        else:
            outage.unlogged += 1

    def recovered(self, key: str) -> bool:
        """Note that ``key`` answered; log the recovery if it had been failing. Returns whether it had."""
        outage = self._open.pop(key, None)
        if outage is None:
            return False
        self._logger.info("✅ %s recovered after %.0f s (%d failures)", key, self._clock() - outage.started, outage.failures)
        return True

    def is_failing(self, key: str) -> bool:
        """Whether ``key`` has failed since it last answered."""
        return key in self._open


class RepeatFilter(logging.Filter):
    """Let a library's repeated line through once per ``REMINDER_SECONDS``, counting the ones it held back.

    Two lines are the same when they differ only in numbers (attempt 3 of 5, a retry delay).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic, reminder_seconds: float = REMINDER_SECONDS) -> None:
        """``clock`` is monotonic seconds."""
        super().__init__()
        self._clock = clock
        self._reminder = reminder_seconds
        self._seen: dict[tuple[str, int, str], tuple[float, int]] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        """Drop a line repeated within the reminder window; note the count on the next one that is let through."""
        if record.levelno < logging.INFO:
            return True
        key = (record.name, record.levelno, _DIGITS.sub("#", record.getMessage()))
        now = self._clock()
        last, held = self._seen.get(key, (None, 0))
        if last is not None and now - last < self._reminder:
            self._seen[key] = (last, held + 1)
            return False
        if held:
            record.msg = f"{record.getMessage()} ({held} similar lines held back)"
            record.args = None
        self._seen[key] = (now, 0)
        return True


def install_repeat_filter(*logger_names: str, prefix: str | None = None) -> None:
    """Attach one RepeatFilter to each named logger, and to every existing logger under ``prefix``, once."""
    names = list(logger_names)
    if prefix is not None:
        names += [name for name in list(logging.root.manager.loggerDict) if name == prefix or name.startswith(f"{prefix}.")]
    for name in names:
        target = logging.getLogger(name)
        if not any(isinstance(existing, RepeatFilter) for existing in target.filters):
            target.addFilter(RepeatFilter())
