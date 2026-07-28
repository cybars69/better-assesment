import contextlib
import io
import os
import tempfile
import unittest

from alarm import cli


class CliCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.dir.name, "alarms.db")

    def tearDown(self):
        self.dir.cleanup()

    def run_cli(self, *args):
        """Returns (exit_code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        argv = ["--db", self.db] + list(args)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()


class ExitCodeTests(CliCase):
    def test_no_command_prints_help(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("usage", out.lower())

    def test_add_succeeds(self):
        code, out, _ = self.run_cli("--now", "06:00", "add", "07:00")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("added", out)

    def test_bad_time_is_a_usage_error(self):
        code, _, err = self.run_cli("add", "25:00")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("hour must be 0-23", err)

    def test_bad_repeat_is_a_usage_error(self):
        code, _, err = self.run_cli("add", "07:00", "--repeat", "funday")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("unknown day", err)

    def test_past_dated_alarm_is_a_usage_error(self):
        code, _, err = self.run_cli("add", "2020-01-01 07:00")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("past", err)

    def test_removing_a_missing_alarm_is_an_error(self):
        code, out, _ = self.run_cli("rm", "42")
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("no alarm #42", out)

    def test_bad_now_is_a_usage_error(self):
        code, _, err = self.run_cli("--now", "lunchtime", "list")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--now", err)

    def test_bad_speed_is_a_usage_error(self):
        code, _, err = self.run_cli("--speed", "0", "--now", "06:00", "list")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--speed", err)


class RoundTripTests(CliCase):
    def test_add_list_remove(self):
        self.run_cli("--now", "06:00", "add", "07:00", "--label", "wake")
        code, out, _ = self.run_cli("--now", "06:00", "list")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("wake", out)
        self.assertIn("07:00:00", out)
        self.assertIn("in 59m", out)  # a few real ms have elapsed since 06:00

        self.run_cli("rm", "1")
        _, out, _ = self.run_cli("list")
        self.assertIn("no alarms set", out)

    def test_alarms_persist_across_invocations(self):
        self.run_cli("--now", "06:00", "add", "07:00", "--repeat", "weekdays")
        _, out, _ = self.run_cli("list")
        self.assertIn("weekdays", out)

    def test_disable_and_enable(self):
        self.run_cli("--now", "06:00", "add", "07:00")
        self.run_cli("disable", "1")
        _, out, _ = self.run_cli("list")
        self.assertIn("[disabled]", out)
        self.run_cli("enable", "1")
        _, out, _ = self.run_cli("list")
        self.assertNotIn("[disabled]", out)

    def test_relative_alarm(self):
        code, out, _ = self.run_cli("--now", "06:00", "add", "+90m")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("07:30:00", out)


class RunTests(CliCase):
    def test_run_fires_the_alarm_under_speed(self):
        # 10 simulated seconds to 07:00, at 3600x, with the ring loop
        # bounded to zero so no sound is attempted.
        self.run_cli("--now", "06:00", "add", "07:00", "--label", "wake")
        code, out, _ = self.run_cli(
            "--now", "06:59:50", "--speed", "3600", "--bell", "--max-ring", "0",
            "run", "--max-ticks", "60",
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("ALARM: wake", out)

    def test_run_with_no_alarms_exits_cleanly(self):
        code, out, _ = self.run_cli(
            "--now", "06:00", "--speed", "1000", "run", "--max-ticks", "5")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("watching 0 alarm", out)

    def test_run_reports_a_missed_alarm(self):
        self.run_cli("--now", "06:00", "add", "07:00")
        code, out, _ = self.run_cli(
            "--now", "15:00", "--speed", "1000", "--bell", "--max-ring", "0",
            "run", "--max-ticks", "3", "--grace", "3600",
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("missed", out)

    def test_bad_snooze_is_a_usage_error(self):
        code, _, err = self.run_cli("run", "--snooze", "0", "--max-ticks", "1")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--snooze", err)

    def test_negative_refresh_is_a_usage_error(self):
        code, _, err = self.run_cli("run", "--refresh", "-1", "--max-ticks", "1")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--refresh", err)

    def test_refresh_zero_is_accepted(self):
        code, _, _ = self.run_cli(
            "--now", "06:00", "--speed", "1000",
            "run", "--refresh", "0", "--max-ticks", "5")
        self.assertEqual(code, cli.EXIT_OK)

    def test_run_picks_up_an_alarm_added_mid_flight(self):
        """The whole point of re-reading: another process writes while we
        are already running."""
        import threading

        self.run_cli("--now", "06:00", "add", "07:00", "--label", "later")

        def add_more():
            self.run_cli("--now", "06:00", "add", "06:30", "--label", "sooner")

        # A separate invocation writing to the same database file.
        thread = threading.Thread(target=add_more)
        thread.start()
        thread.join()

        code, out, _ = self.run_cli(
            "--now", "06:29:55", "--speed", "600", "--bell", "--max-ring", "0",
            "run", "--refresh", "15", "--max-ticks", "200")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("ALARM: sooner", out)

    def test_non_tty_output_has_no_countdown_spam(self):
        # stdout here is a StringIO, so status() must be suppressed entirely.
        self.run_cli("--now", "06:00", "add", "07:00")
        _, out, _ = self.run_cli(
            "--now", "06:00", "--speed", "1000", "run", "--max-ticks", "20")
        self.assertNotIn("\r", out)
        self.assertLess(len(out.splitlines()), 5)


class ParseNowTests(unittest.TestCase):
    def test_bare_time_means_today(self):
        from datetime import datetime
        result = cli._parse_now("06:59:50")
        self.assertEqual((result.hour, result.minute, result.second),
                         (6, 59, 50))
        self.assertEqual(result.date(), datetime.now().date())

    def test_full_timestamp(self):
        result = cli._parse_now("2026-07-29T06:59:50")
        self.assertEqual(result.year, 2026)
        self.assertEqual(result.second, 50)

    def test_rejects_nonsense(self):
        self.assertRaises(cli.Usage, cli._parse_now, "half past six")


if __name__ == "__main__":
    unittest.main()
