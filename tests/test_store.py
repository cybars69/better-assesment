import os
import sqlite3
import tempfile
import unittest
from datetime import datetime

from alarm import store as store_mod
from alarm.store import Store, StoreError, from_iso, to_iso


def dt(*args):
    return datetime(*args)


class TempDbTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "alarms.db")
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()


class IsoTests(unittest.TestCase):
    def test_round_trip(self):
        value = dt(2026, 7, 28, 7, 0, 30)
        self.assertEqual(from_iso(to_iso(value)), value)

    def test_none_passes_through(self):
        self.assertIsNone(to_iso(None))
        self.assertIsNone(from_iso(None))

    def test_no_deprecation_warning_on_insert(self):
        # The implicit sqlite3 datetime adapters warn from 3.12; we convert
        # explicitly so nothing should be emitted here.
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with tempfile.TemporaryDirectory() as tmp:
                store = Store(os.path.join(tmp, "a.db"))
                store.add("07:00", None, dt(2026, 7, 28, 7, 0))
                store.close()


class CrudTests(TempDbTest):
    def test_add_and_get(self):
        alarm = self.store.add("07:00", "daily", dt(2026, 7, 28, 7, 0), "wake")
        fetched = self.store.get(alarm.id)
        self.assertEqual(fetched.spec_text, "07:00")
        self.assertEqual(fetched.repeat_text, "daily")
        self.assertEqual(fetched.label, "wake")
        self.assertEqual(fetched.next_fire, dt(2026, 7, 28, 7, 0))
        self.assertTrue(fetched.enabled)

    def test_list_sorted_by_next_fire(self):
        self.store.add("09:00", None, dt(2026, 7, 28, 9, 0))
        self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        order = [a.spec_text for a in self.store.list()]
        self.assertEqual(order, ["07:00", "09:00"])

    def test_remove(self):
        alarm = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.assertTrue(self.store.remove(alarm.id))
        self.assertIsNone(self.store.get(alarm.id))

    def test_remove_missing_returns_false(self):
        self.assertFalse(self.store.remove(999))

    def test_ids_are_never_reused(self):
        first = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.store.remove(first.id)
        second = self.store.add("08:00", None, dt(2026, 7, 28, 8, 0))
        self.assertNotEqual(second.id, first.id)

    def test_disable_hides_from_enabled_list(self):
        alarm = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.store.set_enabled(alarm.id, False)
        self.assertEqual(self.store.list(include_disabled=False), [])
        self.assertEqual(len(self.store.list()), 1)

    def test_record_fire_reschedules(self):
        alarm = self.store.add("07:00", "daily", dt(2026, 7, 28, 7, 0))
        self.store.record_fire(alarm.id, dt(2026, 7, 28, 7, 0),
                               dt(2026, 7, 29, 7, 0))
        fetched = self.store.get(alarm.id)
        self.assertEqual(fetched.next_fire, dt(2026, 7, 29, 7, 0))
        self.assertEqual(fetched.last_fired, dt(2026, 7, 28, 7, 0))

    def test_record_fire_with_no_next_deletes(self):
        alarm = self.store.add("07:00", None, dt(2026, 7, 28, 7, 0))
        self.store.record_fire(alarm.id, dt(2026, 7, 28, 7, 0), None)
        self.assertIsNone(self.store.get(alarm.id))

    def test_spec_property_reparses(self):
        alarm = self.store.add("07:00", "weekdays", dt(2026, 7, 28, 7, 0))
        self.assertEqual(alarm.spec.hour, 7)
        self.assertEqual(alarm.spec.days, frozenset(range(5)))


class PersistenceTests(unittest.TestCase):
    def test_survives_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alarms.db")
            store = Store(path)
            store.add("07:00", "daily", dt(2026, 7, 28, 7, 0), "wake")
            store.close()

            reopened = Store(path)
            alarms = reopened.list()
            self.assertEqual(len(alarms), 1)
            self.assertEqual(alarms[0].label, "wake")
            reopened.close()

    def test_creates_parent_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "deeper", "alarms.db")
            store = Store(path)
            store.close()
            self.assertTrue(os.path.isfile(path))

    def test_schema_version_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alarms.db")
            Store(path).close()
            conn = sqlite3.connect(path)
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.close()
            self.assertEqual(version, store_mod.SCHEMA_VERSION)

    def test_future_schema_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alarms.db")
            Store(path).close()
            conn = sqlite3.connect(path)
            conn.execute("PRAGMA user_version=999")
            conn.close()
            self.assertRaises(StoreError, Store, path)


class ConcurrencyTests(unittest.TestCase):
    def test_second_connection_can_write_while_first_is_open(self):
        # `alarm run` holds a connection for hours while `alarm add` writes.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alarms.db")
            runner = Store(path)
            adder = Store(path)
            adder.add("07:00", None, dt(2026, 7, 28, 7, 0))
            self.assertEqual(len(runner.list()), 1)
            runner.close()
            adder.close()

    def test_wal_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alarms.db")
            store = Store(path)
            mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
            store.close()
            self.assertEqual(mode.lower(), "wal")


class CorruptionTests(unittest.TestCase):
    def test_garbage_file_is_quarantined_and_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "alarms.db")
            with open(path, "wb") as handle:
                handle.write(b"this is definitely not a sqlite database" * 40)

            import io
            import sys
            saved, sys.stderr = sys.stderr, io.StringIO()
            try:
                store = Store(path)
            finally:
                sys.stderr = saved

            # Usable again, and the bad file was kept rather than destroyed.
            store.add("07:00", None, dt(2026, 7, 28, 7, 0))
            self.assertEqual(len(store.list()), 1)
            store.close()
            leftovers = [n for n in os.listdir(tmp) if ".corrupt-" in n]
            self.assertEqual(len(leftovers), 1)


if __name__ == "__main__":
    unittest.main()
