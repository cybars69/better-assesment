"""Scheduler behaviour, driven entirely by FakeClock.

Not one of these tests sleeps for real. A test that takes measurable wall
time means the clock injection has a hole in it.
"""

import unittest
from datetime import datetime, timedelta

from alarm import timespec
from alarm.clock import FakeClock
from alarm.scheduler import DISMISS, SNOOZE, Scheduler
from alarm.store import Store


def dt(*args):
    return datetime(*args)


class Ring(object):
    """Records every ring and replays scripted outcomes."""

    def __init__(self, outcomes=None):
        self.calls = []
        self.outcomes = list(outcomes or [])

    def __call__(self, alarm, scheduled, late):
        self.calls.append({"id": alarm.id, "scheduled": scheduled, "late": late})
        if self.outcomes:
            return self.outcomes.pop(0)
        return (DISMISS, None)

    @property
    def count(self):
        return len(self.calls)


class Events(object):
    def __init__(self):
        self.seen = []

    def __call__(self, kind, **kw):
        self.seen.append((kind, kw))

    def kinds(self):
        return [k for k, _ in self.seen]

    def of(self, kind):
        return [kw for k, kw in self.seen if k == kind]


class SchedulerCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.events = Events()

    def tearDown(self):
        self.store.close()

    def build(self, start, ring=None, **kwargs):
        self.clock = FakeClock(start)
        self.ring = ring or Ring()
        kwargs.setdefault("tick", 0.5)
        # Read-through by default so these tests exercise firing behaviour,
        # not cache timing. RefreshTests covers the cache on its own.
        kwargs.setdefault("refresh", 0)
        return Scheduler(self.store, self.clock, self.ring,
                         on_event=self.events, **kwargs)


class FiringTests(SchedulerCase):
    def test_fires_when_due(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 7, 0, 0))
        engine.poll()
        self.assertEqual(self.ring.count, 1)

    def test_does_not_fire_early(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 6, 59, 59))
        engine.poll()
        self.assertEqual(self.ring.count, 0)

    def test_one_shot_is_removed_after_firing(self):
        alarm = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 7, 0))
        engine.poll()
        self.assertIsNone(self.store.get(alarm.id))

    def test_disabled_alarm_never_fires(self):
        alarm = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.store.set_enabled(alarm.id, False)
        engine = self.build(dt(2026, 7, 28, 8, 0))
        engine.poll()
        self.assertEqual(self.ring.count, 0)

    def test_multiple_due_alarms_fire_in_time_order(self):
        self.store.add("07:05", None, dt(2026, 7, 28, 7, 5))
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 7, 10))
        engine.poll()
        self.assertEqual([c["scheduled"] for c in self.ring.calls],
                         [dt(2026, 7, 28, 7, 0), dt(2026, 7, 28, 7, 5)])

    def test_run_loop_reaches_the_alarm(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 6, 59, 58))
        engine.run(max_ticks=20)
        self.assertEqual(self.ring.count, 1)

    def test_run_never_sleeps_longer_than_the_tick(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 1, 0), tick=0.5)
        engine.run(max_ticks=30)
        # Six hours away, but every nap is bounded so Ctrl-C stays responsive.
        self.assertTrue(all(s <= 0.5 for s in self.clock.sleeps),
                        self.clock.sleeps)


class GraceTests(SchedulerCase):
    def test_late_within_grace_still_rings(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 7, 30), grace=3600)
        engine.poll()
        self.assertEqual(self.ring.count, 1)
        self.assertAlmostEqual(self.ring.calls[0]["late"], 1800)

    def test_late_beyond_grace_is_missed_not_rung(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 15, 0), grace=3600)
        engine.poll()
        self.assertEqual(self.ring.count, 0)
        self.assertEqual(len(self.events.of("missed")), 1)

    def test_grace_zero_always_rings(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 30, 7, 0), grace=0)
        engine.poll()
        self.assertEqual(self.ring.count, 1)

    def test_missed_repeating_alarm_advances_into_the_future(self):
        self.store.add("07:00", "daily", dt(2026, 7, 28, 7, 0))
        now = dt(2026, 7, 31, 12, 0)
        engine = self.build(now, grace=3600)
        engine.poll()
        self.assertEqual(self.ring.count, 0)
        remaining = self.store.list()[0]
        self.assertGreater(remaining.next_fire, now)
        self.assertEqual(remaining.next_fire, dt(2026, 8, 1, 7, 0))


class DedupeTests(SchedulerCase):
    def test_does_not_refire_within_the_dedupe_window(self):
        # A daily alarm rescheduled to a *past* slot would otherwise ring
        # twice in a row; this is the DST fall-back shape.
        alarm = self.store.add("01:30", "daily", dt(2026, 11, 1, 1, 30))
        engine = self.build(dt(2026, 11, 1, 1, 30), dedupe=90)
        engine.poll()
        self.assertEqual(self.ring.count, 1)

        # The hour repeats: wall clock goes back to 01:30 again.
        self.store.reschedule(alarm.id, dt(2026, 11, 1, 1, 30))
        self.clock.advance(30)
        engine.poll()
        self.assertEqual(self.ring.count, 1, "fired twice in the repeated hour")

    def test_refires_after_the_dedupe_window(self):
        alarm = self.store.add("01:30", "daily", dt(2026, 11, 1, 1, 30))
        engine = self.build(dt(2026, 11, 1, 1, 30), dedupe=90)
        engine.poll()
        self.store.reschedule(alarm.id, dt(2026, 11, 1, 1, 30))
        self.clock.advance(120)
        engine.poll()
        self.assertEqual(self.ring.count, 2)


class SpringForwardTests(SchedulerCase):
    def test_alarm_in_the_dst_gap_still_fires(self):
        # 2026-03-08 02:30 does not exist in US local time; the clock leaps
        # 02:00 -> 03:00. Because the check is `now >= target`, the alarm
        # fires at the first real instant instead of vanishing.
        self.store.add("02:30", "daily", dt(2026, 3, 8, 2, 30))
        engine = self.build(dt(2026, 3, 8, 1, 59, 59))
        engine.poll()
        self.assertEqual(self.ring.count, 0)

        self.clock.jump_wall(3601)  # 01:59:59 -> 03:00:00
        engine.poll()
        self.assertEqual(self.ring.count, 1)
        self.assertLess(self.ring.calls[0]["late"], 3600)


class SnoozeTests(SchedulerCase):
    def test_snooze_reschedules_and_rings_again(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        ring = Ring([(SNOOZE, 540), (DISMISS, None)])
        engine = self.build(dt(2026, 7, 28, 7, 0), ring=ring)

        engine.poll()
        self.assertEqual(ring.count, 1)
        self.assertEqual(self.store.list()[0].next_fire, dt(2026, 7, 28, 7, 9))

        self.clock.advance(540)
        engine.poll()
        self.assertEqual(ring.count, 2)

    def test_short_snooze_is_not_eaten_by_dedupe(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        ring = Ring([(SNOOZE, 30), (DISMISS, None)])
        engine = self.build(dt(2026, 7, 28, 7, 0), ring=ring, dedupe=90)
        engine.poll()
        self.clock.advance(30)
        engine.poll()
        self.assertEqual(ring.count, 2, "30s snooze swallowed by the 90s window")

    def test_snoozed_daily_alarm_does_not_drift(self):
        # Scheduled 07:00, snoozed twice, dismissed at 07:18. Tomorrow must
        # still be 07:00.
        self.store.add("07:00", "daily", dt(2026, 7, 28, 7, 0))
        ring = Ring([(SNOOZE, 540), (SNOOZE, 540), (DISMISS, None)])
        engine = self.build(dt(2026, 7, 28, 7, 0), ring=ring)

        engine.poll()
        self.clock.advance(540)
        engine.poll()
        self.clock.advance(540)
        engine.poll()

        self.assertEqual(ring.count, 3)
        self.assertEqual(self.store.list()[0].next_fire, dt(2026, 7, 29, 7, 0))


class RepeatTests(SchedulerCase):
    def test_daily_alarm_survives_firing(self):
        alarm = self.store.add("07:00", "daily", dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 7, 0))
        engine.poll()
        self.assertEqual(self.store.get(alarm.id).next_fire,
                         dt(2026, 7, 29, 7, 0))

    def test_weekday_alarm_skips_the_weekend(self):
        # 2026-07-31 is a Friday.
        alarm = self.store.add("07:00", "weekdays", dt(2026, 7, 31, 7, 0))
        engine = self.build(dt(2026, 7, 31, 7, 0))
        engine.poll()
        self.assertEqual(self.store.get(alarm.id).next_fire,
                         dt(2026, 8, 3, 7, 0))

    def test_repeat_fires_on_consecutive_days(self):
        self.store.add("07:00", "daily", dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 7, 0))
        for _ in range(3):
            engine.poll()
            self.clock.advance(86400)
        self.assertEqual(self.ring.count, 3)


class CountingStore(object):
    """Wraps a Store and counts full schedule reads."""

    def __init__(self, inner):
        self.inner = inner
        self.list_calls = 0

    def list(self, **kwargs):
        self.list_calls += 1
        return self.inner.list(**kwargs)

    def __getattr__(self, name):
        return getattr(self.inner, name)


class RefreshTests(SchedulerCase):
    def build_counting(self, start, refresh, **kwargs):
        self.counter = CountingStore(self.store)
        self.clock = FakeClock(start)
        self.ring = Ring()
        kwargs.setdefault("tick", 0.5)
        return Scheduler(self.counter, self.clock, self.ring,
                         refresh=refresh, on_event=self.events, **kwargs)

    def test_cache_collapses_many_ticks_into_one_read(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 0), refresh=15)
        engine.run(max_ticks=20)          # 10 simulated seconds
        self.assertEqual(self.counter.list_calls, 1)
        self.assertEqual(len(self.events.of("reload")), 1)

    def test_cache_reloads_once_per_interval(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 0), refresh=15)
        # 120 ticks poll at t=0.0 .. 59.5 (the nap follows each poll).
        engine.run(max_ticks=120)
        self.assertEqual(self.counter.list_calls, 4)   # t=0, 15, 30, 45
        self.assertEqual(len(self.events.of("reload")), 4)

    def test_refresh_zero_reads_every_tick(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 0), refresh=0)
        engine.run(max_ticks=20)
        # Two reads per tick: the due check and the deadline calculation.
        self.assertEqual(self.counter.list_calls, 40)
        self.assertEqual(self.events.of("reload"), [])

    def test_externally_added_alarm_is_picked_up_after_the_interval(self):
        engine = self.build_counting(dt(2026, 7, 28, 6, 0, 0), refresh=15)
        engine.poll()                                  # primes the cache
        # Another `alarm add` process writes while we are running.
        self.store.add("06:00:05", None, dt(2026, 7, 28, 6, 0, 5))

        self.clock.advance(6)                          # cache still warm
        engine.poll()
        self.assertEqual(self.ring.count, 0)

        self.clock.advance(10)                         # 16s > refresh
        engine.poll()
        self.assertEqual(self.ring.count, 1)

    def test_externally_removed_alarm_never_fires_from_a_stale_cache(self):
        alarm = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 59, 59), refresh=60)
        engine.poll()                                  # caches the alarm
        self.store.remove(alarm.id)                    # another process rms it

        self.clock.advance(30)                         # cache still warm
        engine.poll()
        # The per-alarm re-read in poll() catches the deletion even though
        # the cached snapshot still lists it.
        self.assertEqual(self.ring.count, 0)

    def test_firing_invalidates_the_cache(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 7, 0), refresh=600)
        engine.poll()
        self.assertEqual(self.ring.count, 1)
        # The one-shot is gone; a stale cache would still report a deadline.
        self.assertIsNone(engine.next_deadline())

    def test_snooze_invalidates_the_cache(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.counter = CountingStore(self.store)
        self.clock = FakeClock(dt(2026, 7, 28, 7, 0))
        self.ring = Ring([(SNOOZE, 300), (DISMISS, None)])
        engine = Scheduler(self.counter, self.clock, self.ring, tick=0.5,
                           refresh=600, on_event=self.events)
        engine.poll()
        self.assertEqual(engine.next_deadline(), dt(2026, 7, 28, 7, 5))

    def test_explicit_invalidate_forces_a_read(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 0), refresh=600)
        engine.alarms()
        engine.alarms()
        self.assertEqual(self.counter.list_calls, 1)
        engine.invalidate()
        engine.alarms()
        self.assertEqual(self.counter.list_calls, 2)

    def test_cache_uses_monotonic_not_wall_clock(self):
        """A system clock step must not reload the schedule."""
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 0), refresh=15)
        engine.alarms()
        self.clock.jump_wall(9 * 3600)   # wall leaps, monotonic does not
        engine.alarms()
        self.assertEqual(self.counter.list_calls, 1)

    def test_due_alarm_still_fires_on_time_within_the_cache_window(self):
        """Caching must not delay an alarm we already know about."""
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build_counting(dt(2026, 7, 28, 6, 59, 59), refresh=600)
        engine.run(max_ticks=10)
        self.assertEqual(self.ring.count, 1)
        self.assertLess(self.ring.calls[0]["late"], 1.0)


class SuspendingClock(FakeClock):
    """Wall clock leaps during a sleep while monotonic stays put -- what a
    laptop lid closing actually looks like."""

    def __init__(self, start, at_sleep, leap):
        FakeClock.__init__(self, start)
        self._at = at_sleep
        self._leap = leap
        self._n = 0

    def sleep(self, seconds):
        FakeClock.sleep(self, seconds)
        self._n += 1
        if self._n == self._at:
            self.jump_wall(self._leap)


class ClockJumpTests(SchedulerCase):
    def test_suspend_during_sleep_is_detected(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.clock = SuspendingClock(dt(2026, 7, 28, 1, 0), at_sleep=2,
                                     leap=8 * 3600)
        self.ring = Ring()
        engine = Scheduler(self.store, self.clock, self.ring, tick=0.5,
                           grace=3600, on_event=self.events)
        engine.run(max_ticks=5)

        jumps = self.events.of("clock_jump")
        self.assertEqual(len(jumps), 1)
        self.assertAlmostEqual(jumps[0]["drift"], 8 * 3600, delta=1)

    def test_alarm_passed_during_suspend_is_reported_missed(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.clock = SuspendingClock(dt(2026, 7, 28, 1, 0), at_sleep=1,
                                     leap=8 * 3600)
        self.ring = Ring()
        engine = Scheduler(self.store, self.clock, self.ring, tick=0.5,
                           grace=3600, on_event=self.events)
        engine.run(max_ticks=4)
        self.assertEqual(self.ring.count, 0)
        self.assertEqual(len(self.events.of("missed")), 1)

    def test_normal_ticking_reports_no_jump(self):
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        engine = self.build(dt(2026, 7, 28, 1, 0))
        engine.run(max_ticks=20)
        self.assertEqual(self.events.of("clock_jump"), [])


class SpeedTests(unittest.TestCase):
    def test_scaled_clock_matches_fake_clock_semantics(self):
        """--speed is not a special path: ScaledClock and FakeClock satisfy
        the same interface, so the demo flag is covered by these tests."""
        from alarm.clock import ScaledClock

        base = FakeClock(dt(2026, 7, 28, 6, 59, 50))
        scaled = ScaledClock(dt(2026, 7, 28, 6, 59, 50), speed=60, base=base)
        scaled.sleep(60)          # 60 simulated seconds
        self.assertEqual(base.sleeps, [1.0])   # ...is 1 real second
        self.assertEqual(scaled.now(), dt(2026, 7, 28, 7, 0, 50))


class NoRealSleepTest(unittest.TestCase):
    def test_suite_does_not_touch_time_sleep(self):
        """A scenario spanning six simulated hours must cost no real time."""
        import time as real_time

        store = Store(":memory:")
        try:
            store.add("07:00", "daily", dt(2026, 7, 28, 7, 0))
            clock = FakeClock(dt(2026, 7, 28, 1, 0))
            engine = Scheduler(store, clock, Ring(), tick=0.5, grace=0)
            started = real_time.monotonic()
            engine.run(max_ticks=2000)
            elapsed = real_time.monotonic() - started
        finally:
            store.close()
        self.assertLess(elapsed, 1.0)
        # 2000 ticks x 0.5s = ~16 simulated minutes, in milliseconds.
        self.assertGreater(sum(clock.sleeps), 900)


if __name__ == "__main__":
    unittest.main()
