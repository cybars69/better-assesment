import unittest
from datetime import datetime, timedelta

from alarm import timespec
from alarm.timespec import SpecError


def dt(*args):
    return datetime(*args)


class ParseClockTests(unittest.TestCase):
    def test_basic_24h(self):
        spec = timespec.parse("07:00")
        self.assertEqual((spec.hour, spec.minute, spec.second), (7, 0, 0))

    def test_single_digit_hour(self):
        spec = timespec.parse("7:05")
        self.assertEqual((spec.hour, spec.minute), (7, 5))

    def test_with_seconds(self):
        spec = timespec.parse("06:30:15")
        self.assertEqual((spec.hour, spec.minute, spec.second), (6, 30, 15))

    def test_bare_hour(self):
        self.assertEqual(timespec.parse("7").hour, 7)

    def test_pm(self):
        self.assertEqual(timespec.parse("7pm").hour, 19)

    def test_am_with_minutes(self):
        spec = timespec.parse("7:30am")
        self.assertEqual((spec.hour, spec.minute), (7, 30))

    def test_midnight_is_12am(self):
        # The classic inversion: 12am is 00:00, not 12:00.
        self.assertEqual(timespec.parse("12:00am").hour, 0)

    def test_noon_is_12pm(self):
        self.assertEqual(timespec.parse("12:00pm").hour, 12)

    def test_midnight_24h(self):
        self.assertEqual(timespec.parse("00:00").hour, 0)

    def test_whitespace_tolerated(self):
        self.assertEqual(timespec.parse("  07:00  ").hour, 7)

    def test_rejects_hour_25(self):
        self.assertRaises(SpecError, timespec.parse, "25:00")

    def test_rejects_minute_60(self):
        self.assertRaises(SpecError, timespec.parse, "07:60")

    def test_rejects_second_60(self):
        self.assertRaises(SpecError, timespec.parse, "07:00:60")

    def test_rejects_negative(self):
        self.assertRaises(SpecError, timespec.parse, "-1:00")

    def test_rejects_hour_13_with_ampm(self):
        self.assertRaises(SpecError, timespec.parse, "13pm")

    def test_rejects_hour_0_with_ampm(self):
        self.assertRaises(SpecError, timespec.parse, "0am")

    def test_rejects_empty(self):
        self.assertRaises(SpecError, timespec.parse, "")
        self.assertRaises(SpecError, timespec.parse, "   ")

    def test_rejects_garbage(self):
        self.assertRaises(SpecError, timespec.parse, "breakfast")

    def test_rejects_unicode_digits(self):
        # int("٧") == 7, so a .isdigit() check would let this through.
        self.assertRaises(SpecError, timespec.parse, "٧:00")


class ParseDelayTests(unittest.TestCase):
    def test_minutes(self):
        self.assertEqual(timespec.parse("+90m").delta, timedelta(minutes=90))

    def test_hours(self):
        self.assertEqual(timespec.parse("+2h").delta, timedelta(hours=2))

    def test_compound(self):
        self.assertEqual(timespec.parse("+1h30m").delta,
                         timedelta(hours=1, minutes=30))

    def test_seconds(self):
        self.assertEqual(timespec.parse("+45s").delta, timedelta(seconds=45))

    def test_days(self):
        self.assertEqual(timespec.parse("+2d").delta, timedelta(days=2))

    def test_rejects_zero(self):
        self.assertRaises(SpecError, timespec.parse, "+0m")

    def test_rejects_bare_plus(self):
        self.assertRaises(SpecError, timespec.parse, "+")

    def test_rejects_unitless(self):
        self.assertRaises(SpecError, timespec.parse, "+90")

    def test_delay_cannot_repeat(self):
        self.assertRaises(SpecError, timespec.parse, "+90m", "daily")

    def test_absurd_delay_overflows_cleanly(self):
        spec = timespec.parse("+99999999d")
        with self.assertRaises(SpecError):
            timespec.next_occurrence(spec, dt(2026, 7, 28, 12, 0))


class ParseAbsoluteTests(unittest.TestCase):
    def test_dated(self):
        spec = timespec.parse("2026-07-29 06:30")
        self.assertEqual(spec.when, dt(2026, 7, 29, 6, 30))

    def test_dated_with_t(self):
        spec = timespec.parse("2026-07-29T06:30")
        self.assertEqual(spec.when, dt(2026, 7, 29, 6, 30))

    def test_leap_day_accepted(self):
        spec = timespec.parse("2028-02-29 06:30")
        self.assertEqual(spec.when.day, 29)

    def test_non_leap_day_rejected(self):
        self.assertRaises(SpecError, timespec.parse, "2027-02-29 06:30")

    def test_month_end_rejected(self):
        self.assertRaises(SpecError, timespec.parse, "2026-04-31 06:30")

    def test_past_date_returns_none(self):
        spec = timespec.parse("2020-01-01 06:30")
        self.assertIsNone(timespec.next_occurrence(spec, dt(2026, 7, 28, 12, 0)))


class ParseRepeatTests(unittest.TestCase):
    def test_daily(self):
        self.assertEqual(timespec.parse_repeat("daily"), frozenset(range(7)))

    def test_weekdays(self):
        self.assertEqual(timespec.parse_repeat("weekdays"), frozenset(range(5)))

    def test_weekends(self):
        self.assertEqual(timespec.parse_repeat("weekends"), frozenset([5, 6]))

    def test_explicit_days(self):
        self.assertEqual(timespec.parse_repeat("mon,wed,fri"),
                         frozenset([0, 2, 4]))

    def test_full_names(self):
        self.assertEqual(timespec.parse_repeat("monday,friday"),
                         frozenset([0, 4]))

    def test_duplicates_collapse(self):
        self.assertEqual(timespec.parse_repeat("mon,mon"), frozenset([0]))

    def test_case_insensitive(self):
        self.assertEqual(timespec.parse_repeat("MON,Wed"), frozenset([0, 2]))

    def test_rejects_unknown_day(self):
        self.assertRaises(SpecError, timespec.parse_repeat, "funday")

    def test_rejects_near_miss(self):
        # 'monsoon' starts with 'mon' but is not a day.
        self.assertRaises(SpecError, timespec.parse_repeat, "monsoon")

    def test_rejects_empty(self):
        self.assertRaises(SpecError, timespec.parse_repeat, "")

    def test_rejects_empty_element(self):
        self.assertRaises(SpecError, timespec.parse_repeat, "mon,,fri")

    def test_round_trip_formatting(self):
        for text in ("daily", "weekdays", "weekends", "mon,wed,fri"):
            self.assertEqual(
                timespec.format_repeat(timespec.parse_repeat(text)), text)


class NextOccurrenceTests(unittest.TestCase):
    def test_later_today(self):
        spec = timespec.parse("07:00")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 6, 0)),
            dt(2026, 7, 28, 7, 0))

    def test_earlier_today_rolls_to_tomorrow(self):
        spec = timespec.parse("07:00")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 9, 0)),
            dt(2026, 7, 29, 7, 0))

    def test_exactly_now_rolls_to_tomorrow(self):
        # Otherwise adding an alarm for the current minute rings instantly.
        spec = timespec.parse("07:00")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 7, 0, 0)),
            dt(2026, 7, 29, 7, 0))

    def test_one_second_before_fires_today(self):
        spec = timespec.parse("07:00")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 6, 59, 59)),
            dt(2026, 7, 28, 7, 0))

    def test_microseconds_stripped(self):
        spec = timespec.parse("07:00")
        result = timespec.next_occurrence(spec, dt(2026, 7, 28, 6, 0, 0, 500))
        self.assertEqual(result.microsecond, 0)

    def test_delay_from_now(self):
        spec = timespec.parse("+90m")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 6, 0)),
            dt(2026, 7, 28, 7, 30))

    def test_delay_crossing_midnight(self):
        spec = timespec.parse("+2h")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 23, 30)),
            dt(2026, 7, 29, 1, 30))

    def test_weekdays_skips_saturday(self):
        # 2026-07-31 is a Friday; 08:00 has passed, so next is Monday.
        spec = timespec.parse("08:00", "weekdays")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 31, 9, 0)),
            dt(2026, 8, 3, 8, 0))

    def test_weekends_from_a_weekday(self):
        spec = timespec.parse("09:00", "weekends")
        result = timespec.next_occurrence(spec, dt(2026, 7, 28, 12, 0))
        self.assertEqual(result, dt(2026, 8, 1, 9, 0))
        self.assertEqual(result.weekday(), 5)

    def test_tomorrow_keyword(self):
        spec = timespec.parse("tomorrow 07:00")
        self.assertEqual(
            timespec.next_occurrence(spec, dt(2026, 7, 28, 6, 0)),
            dt(2026, 7, 29, 7, 0))

    def test_tomorrow_needs_a_time(self):
        self.assertRaises(SpecError, timespec.parse, "tomorrow")


class RescheduleTests(unittest.TestCase):
    def test_daily_advances_one_day(self):
        spec = timespec.parse("07:00", "daily")
        self.assertEqual(
            timespec.next_after_fire(spec, dt(2026, 7, 28, 7, 0)),
            dt(2026, 7, 29, 7, 0))

    def test_one_shot_does_not_repeat(self):
        spec = timespec.parse("07:00")
        self.assertIsNone(timespec.next_after_fire(spec, dt(2026, 7, 28, 7, 0)))

    def test_no_drift_when_snoozed(self):
        # Scheduled 07:00, snoozed and dismissed at 07:27. Tomorrow must
        # still be 07:00, not 07:27.
        spec = timespec.parse("07:00", "daily")
        scheduled = dt(2026, 7, 28, 7, 0)
        self.assertEqual(timespec.next_after_fire(spec, scheduled),
                         dt(2026, 7, 29, 7, 0))

    def test_weekday_repeat_jumps_the_weekend(self):
        spec = timespec.parse("07:00", "weekdays")
        # Friday 2026-07-31 -> Monday 2026-08-03
        self.assertEqual(
            timespec.next_after_fire(spec, dt(2026, 7, 31, 7, 0)),
            dt(2026, 8, 3, 7, 0))


if __name__ == "__main__":
    unittest.main()
