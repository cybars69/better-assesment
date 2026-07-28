"""The tick loop.

Deliberately never sleeps for the whole gap until the next alarm. A six-hour
sleep ignores Ctrl-C, does not survive the laptop suspending, and does not
notice the system clock moving underneath it. Short ticks plus a wall-clock
comparison handle all three.
"""

from __future__ import annotations

from datetime import timedelta

from . import timespec

DISMISS = "dismiss"
SNOOZE = "snooze"

# Wall and monotonic clocks disagreeing by more than this means something
# stepped the clock: NTP, a timezone change, or a resume from suspend.
JUMP_THRESHOLD = 5.0


class Scheduler(object):
    def __init__(self, store, clock, ring, tick=0.5, grace=3600.0,
                 dedupe=90.0, refresh=15.0, on_event=None):
        self.store = store
        self.clock = clock
        self.ring = ring
        self.tick = tick
        self.grace = grace
        self.dedupe = dedupe
        # How stale the in-memory view of the schedule may get. The tick stays
        # short so firing is punctual and Ctrl-C stays responsive; re-reading
        # the database is a separate, slower cadence. 0 reads every tick.
        self.refresh = refresh
        self.on_event = on_event or (lambda kind, **kw: None)
        self._stop = False
        # Scheduled time an alarm *should* have fired at, held across snoozes
        # so a snoozed daily alarm reschedules from 07:00 and not from 07:09.
        self._origin = {}
        self._cache = None
        self._cache_at = None

    def stop(self):
        self._stop = True

    def _emit(self, kind, **kw):
        self.on_event(kind, **kw)

    def invalidate(self):
        """Drop the cached schedule; the next read hits the database."""
        self._cache = None
        self._cache_at = None

    def alarms(self):
        """Enabled alarms, re-read from the database at most every
        ``refresh`` seconds.

        Staleness is measured on the monotonic clock, so a system clock step
        neither wedges the cache nor triggers a stampede of reloads.
        """
        if self.refresh <= 0:
            return self.store.list(include_disabled=False)
        mono = self.clock.monotonic()
        if (self._cache is None or self._cache_at is None
                or mono - self._cache_at >= self.refresh):
            self._cache = self.store.list(include_disabled=False)
            self._cache_at = mono
            self._emit("reload", count=len(self._cache))
        return self._cache

    def next_deadline(self):
        """Earliest next_fire among enabled alarms, or None."""
        pending = [a.next_fire for a in self.alarms()]
        return min(pending) if pending else None

    def _due(self, now):
        due = []
        for alarm in self.alarms():
            if alarm.next_fire > now:
                continue
            # Dedupe absorbs the DST fall-back hour repeating, plus any clock
            # step that would otherwise re-trigger the same alarm.
            if alarm.last_fired is not None:
                since = (now - alarm.last_fired).total_seconds()
                if 0 <= since < self.dedupe:
                    continue
            due.append(alarm)
        due.sort(key=lambda a: (a.next_fire, a.id))
        return due

    def _handle(self, alarm, now):
        late = (now - alarm.next_fire).total_seconds()
        scheduled = self._origin.get(alarm.id, alarm.next_fire)

        if self.grace and late > self.grace:
            # Came due while the machine was asleep, long enough ago that
            # ringing now would just be confusing.
            self._emit("missed", alarm=alarm, scheduled=alarm.next_fire, late=late)
            self._origin.pop(alarm.id, None)
            self._reschedule_after(alarm, scheduled, now, fired=False)
            return

        self._emit("ring", alarm=alarm, scheduled=alarm.next_fire, late=late)
        outcome, seconds = self.ring(alarm, alarm.next_fire, late)

        if outcome == SNOOZE:
            self._origin.setdefault(alarm.id, scheduled)
            when = self.clock.now() + timedelta(seconds=seconds)
            # reschedule, not record_fire: leaving last_fired alone keeps the
            # dedupe window from swallowing a snooze shorter than it.
            self.store.reschedule(alarm.id, when)
            self.invalidate()
            self._emit("snooze", alarm=alarm, until=when, seconds=seconds)
            return

        self._origin.pop(alarm.id, None)
        self._emit("dismiss", alarm=alarm)
        self._reschedule_after(alarm, scheduled, now, fired=True)

    def _reschedule_after(self, alarm, scheduled, now, fired):
        """Repeating alarms advance from their scheduled time, not from now,
        so they do not walk later every day."""
        try:
            following = timespec.next_after_fire(alarm.spec, scheduled)
        except timespec.SpecError as exc:
            self._emit("error", alarm=alarm, message=str(exc))
            following = None

        # A repeat whose next slot is still in the past (long suspend) keeps
        # advancing until it is genuinely in the future.
        guard = 0
        while following is not None and following <= now and guard < 400:
            following = timespec.next_after_fire(alarm.spec, following)
            guard += 1

        self.store.record_fire(alarm.id, now if fired else alarm.last_fired,
                               following)
        # We just changed the row we are holding; never serve it from cache.
        self.invalidate()
        if following is None:
            self._emit("expired", alarm=alarm)

    def poll(self, now=None):
        """One pass: fire everything due. Returns how many alarms were handled."""
        now = now if now is not None else self.clock.now()
        handled = 0
        for alarm in self._due(now):
            # Re-read: an earlier alarm in this batch may have changed it.
            fresh = self.store.get(alarm.id)
            if fresh is None or not fresh.enabled or fresh.next_fire > now:
                continue
            self._handle(fresh, now)
            handled += 1
        return handled

    def run(self, max_ticks=None):
        """Loop until stopped. ``max_ticks`` bounds it for tests."""
        self._stop = False
        last_wall = self.clock.now()
        last_mono = self.clock.monotonic()
        ticks = 0

        while not self._stop:
            if max_ticks is not None and ticks >= max_ticks:
                break
            ticks += 1

            now = self.clock.now()
            mono = self.clock.monotonic()
            wall_delta = (now - last_wall).total_seconds()
            mono_delta = mono - last_mono
            drift = wall_delta - mono_delta
            if abs(drift) > JUMP_THRESHOLD:
                self._emit("clock_jump", drift=drift, now=now)
            last_wall, last_mono = now, mono

            self.poll(now)
            if self._stop:
                break

            deadline = self.next_deadline()
            self._emit("tick", now=self.clock.now(), deadline=deadline)
            if deadline is None:
                nap = self.tick
            else:
                remaining = (deadline - self.clock.now()).total_seconds()
                nap = max(0.0, min(self.tick, remaining))
            self.clock.sleep(nap if nap > 0 else self.tick)
            # Deliberately no baseline reset here. Drift is measured across
            # the whole iteration *including* the sleep, because suspending
            # is precisely what happens during a sleep: the wall clock leaps
            # while CLOCK_MONOTONIC stays put.
        return ticks
