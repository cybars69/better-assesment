"""Time sources.

Everything in this package reads time through a Clock. Nothing else imports
`time` or calls `datetime.now()` -- that is what makes a six-hour alarm
scenario testable in under a millisecond.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta


class Clock:
    """Wall clock + monotonic clock + sleep, injectable."""

    def now(self):
        # type: () -> datetime
        """Naive local wall-clock time. Answers 'is it 07:00 yet'."""
        raise NotImplementedError

    def monotonic(self):
        # type: () -> float
        """Never goes backwards. Used to measure intervals, never to compare
        against an alarm time."""
        raise NotImplementedError

    def sleep(self, seconds):
        # type: (float) -> None
        raise NotImplementedError


class RealClock(Clock):
    def now(self):
        return datetime.now()

    def monotonic(self):
        return time.monotonic()

    def sleep(self, seconds):
        if seconds > 0:
            time.sleep(seconds)


class ScaledClock(Clock):
    """Powers ``--now`` and ``--speed``.

    Wall time advances ``speed`` times faster than reality, starting from
    ``origin``. The monotonic clock is scaled identically so the scheduler's
    jump detection does not mistake a fast demo for a suspended laptop.
    """

    def __init__(self, origin, speed=1.0, base=None):
        # type: (datetime, float, Clock) -> None
        if speed <= 0:
            raise ValueError("speed must be positive")
        self._base = base if base is not None else RealClock()
        self._origin = origin
        self._speed = float(speed)
        self._base_start = self._base.monotonic()

    def _elapsed(self):
        return (self._base.monotonic() - self._base_start) * self._speed

    def now(self):
        return self._origin + timedelta(seconds=self._elapsed())

    def monotonic(self):
        return self._elapsed()

    def sleep(self, seconds):
        # Sleep less real time to cover more simulated time.
        self._base.sleep(seconds / self._speed)


class FakeClock(Clock):
    """Test clock. ``sleep`` jumps instantly and is recorded.

    ``advance`` moves both clocks together (time passing normally).
    ``jump_wall`` moves only the wall clock, simulating an NTP step or a
    laptop resuming from suspend -- which is exactly the divergence the
    scheduler watches for.
    """

    def __init__(self, start):
        # type: (datetime) -> None
        self._now = start
        self._mono = 0.0
        self.sleeps = []  # type: list

    def now(self):
        return self._now

    def monotonic(self):
        return self._mono

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.advance(seconds)

    def advance(self, seconds):
        # type: (float) -> None
        self._now = self._now + timedelta(seconds=seconds)
        self._mono += seconds

    def jump_wall(self, seconds):
        # type: (float) -> None
        """Wall clock moves without monotonic following it."""
        self._now = self._now + timedelta(seconds=seconds)
