import io
import subprocess
import unittest

from alarm import console, ringer


class BackendTests(unittest.TestCase):
    def test_detect_returns_a_pair(self):
        name, argv = ringer.detect_backend()
        self.assertTrue(name is None or isinstance(name, str))
        if argv is not None:
            self.assertIsInstance(argv, list)

    def test_first_existing_skips_missing_paths(self):
        self.assertIsNone(ringer._first_existing(["/no/such/sound.aiff"]))
        self.assertEqual(ringer._first_existing(["/no/such", __file__]), __file__)


class BellFallbackTests(unittest.TestCase):
    def test_forced_bell_writes_bel_and_spawns_nothing(self):
        stream = io.StringIO()
        bell = ringer.Ringer(stream=stream, force_bell=True)
        self.assertEqual(bell.describe(), "terminal bell")
        bell.start()
        self.assertEqual(stream.getvalue(), "\a")
        self.assertTrue(bell.poll_done())
        bell.stop()  # must be a no-op, not a crash

    def test_missing_player_falls_back_instead_of_raising(self):
        bell = ringer.Ringer(stream=io.StringIO(), force_bell=True)
        bell.name = "ghost"
        bell._argv = ["/definitely/not/a/real/player", "x"]
        bell.start()  # OSError swallowed, degraded to the bell
        self.assertIsNone(bell._argv)
        self.assertTrue(bell.poll_done())

    def test_closed_stream_does_not_raise(self):
        stream = io.StringIO()
        stream.close()
        bell = ringer.Ringer(stream=stream, force_bell=True)
        bell.start()  # last resort: silent, but alive

    def test_stop_terminates_a_running_child(self):
        bell = ringer.Ringer(stream=io.StringIO(), force_bell=True)
        bell._proc = subprocess.Popen(
            ["sleep", "30"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        self.assertFalse(bell.poll_done())
        bell.stop()
        self.assertIsNone(bell._proc)

    def test_stop_is_idempotent(self):
        bell = ringer.Ringer(stream=io.StringIO(), force_bell=True)
        bell.stop()
        bell.stop()


class ConsoleTests(unittest.TestCase):
    def test_raw_mode_is_a_noop_without_a_tty(self):
        # The test runner's stdin is not a tty; this must not raise or wedge.
        with console.raw_mode() as interactive:
            self.assertFalse(interactive)

    def test_read_key_returns_none_without_a_tty(self):
        self.assertIsNone(console.read_key(0))

    def test_drain_input_is_safe_without_a_tty(self):
        console.drain_input()

    def test_status_is_suppressed_off_tty(self):
        stream = io.StringIO()
        display = console.Display(stream=stream, use_tty=False)
        display.status("next alarm in 5h")
        self.assertEqual(stream.getvalue(), "")

    def test_status_writes_in_place_on_a_tty(self):
        stream = io.StringIO()
        display = console.Display(stream=stream, use_tty=True)
        display.status("counting")
        self.assertIn("\r", stream.getvalue())

    def test_line_clears_a_pending_status(self):
        stream = io.StringIO()
        display = console.Display(stream=stream, use_tty=True)
        display.status("counting")
        display.line("ALARM")
        self.assertTrue(stream.getvalue().endswith("ALARM\n"))


class DurationTests(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(console.format_duration(45), "45s")

    def test_minutes(self):
        self.assertEqual(console.format_duration(90), "1m 30s")

    def test_hours(self):
        self.assertEqual(console.format_duration(3661), "1h 01m 01s")

    def test_negative_clamps_to_zero(self):
        self.assertEqual(console.format_duration(-10), "0s")

    def test_fractional_truncates(self):
        self.assertEqual(console.format_duration(59.9), "59s")


if __name__ == "__main__":
    unittest.main()
