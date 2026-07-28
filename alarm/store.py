"""Persistence on stdlib sqlite3.

SQLite does the locking, the atomic commit, the crash-safety and the ID
allocation, so none of that is hand-rolled here.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime

try:
    import sqlite3
except ImportError:  # pragma: no cover - only on a stripped-down Python build
    sqlite3 = None

from . import timespec

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alarms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    label       TEXT,
    spec        TEXT NOT NULL,
    repeat      TEXT,
    next_fire   TEXT NOT NULL,
    last_fired  TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1
);
"""

_ISO = "%Y-%m-%dT%H:%M:%S"


class StoreError(Exception):
    pass


def to_iso(value):
    # type: (datetime) -> str
    return None if value is None else value.strftime(_ISO)


def from_iso(text):
    # type: (str) -> datetime
    # Explicit conversion. The implicit sqlite3 datetime adapters are
    # deprecated as of 3.12 and warn on every insert.
    return None if text is None else datetime.strptime(text, _ISO)


class Alarm(object):
    __slots__ = ("id", "label", "spec_text", "repeat_text", "next_fire",
                 "last_fired", "enabled")

    def __init__(self, id, label, spec_text, repeat_text, next_fire,
                 last_fired, enabled):
        self.id = id
        self.label = label
        self.spec_text = spec_text
        self.repeat_text = repeat_text
        self.next_fire = next_fire
        self.last_fired = last_fired
        self.enabled = enabled

    @property
    def spec(self):
        return timespec.parse(self.spec_text, self.repeat_text)

    def describe(self):
        bits = ["#%d" % self.id, self.spec_text]
        if self.repeat_text:
            bits.append("(%s)" % self.repeat_text)
        if self.label:
            bits.append("- %s" % self.label)
        if not self.enabled:
            bits.append("[disabled]")
        return " ".join(bits)


def default_db_path():
    # type: () -> str
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "cli-alarm", "alarms.db")


def _quarantine(path):
    """Move a corrupt DB aside so the next run starts clean instead of every
    future invocation failing identically."""
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    ruined = "%s.corrupt-%s" % (path, stamp)
    try:
        os.replace(path, ruined)
    except OSError as exc:
        raise StoreError("database at %s is corrupt and cannot be moved: %s"
                         % (path, exc))
    sys.stderr.write(
        "warning: %s was corrupt; moved to %s and started fresh\n"
        % (path, ruined)
    )
    return ruined


class Store(object):
    def __init__(self, path=None):
        if sqlite3 is None:
            raise StoreError(
                "this Python was built without sqlite3, which cli-alarm needs "
                "for its schedule"
            )
        self.path = path or default_db_path()
        if self.path != ":memory:":
            directory = os.path.dirname(self.path)
            if directory:
                os.makedirs(directory, exist_ok=True)
        self._conn = self._connect()

    def _connect(self):
        try:
            conn = self._open(self.path)
        except sqlite3.DatabaseError:
            if self.path == ":memory:":
                raise
            _quarantine(self.path)
            conn = self._open(self.path)
        return conn

    def _open(self, path):
        # isolation_level=None: we manage transactions explicitly so that
        # read-modify-write takes a write lock up front (BEGIN IMMEDIATE)
        # rather than racing and failing to upgrade later.
        conn = sqlite3.connect(path, isolation_level=None, timeout=5.0)
        conn.row_factory = sqlite3.Row
        # WAL: `alarm run` holds a connection for hours while `alarm add`
        # needs to write. :memory: does not support WAL.
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if row is not None and row[0] != "ok":
            raise sqlite3.DatabaseError("integrity_check: %s" % row[0])
        conn.executescript(_SCHEMA)
        self._migrate(conn)
        return conn

    def _migrate(self, conn):
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            return
        if version > SCHEMA_VERSION:
            raise StoreError(
                "database schema v%d is newer than this build understands (v%d)"
                % (version, SCHEMA_VERSION)
            )
        # v0 -> v1 is just the CREATE TABLE above. Future steps land here.
        conn.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- reads ------------------------------------------------------------

    def _row(self, row):
        return Alarm(
            id=row["id"],
            label=row["label"],
            spec_text=row["spec"],
            repeat_text=row["repeat"],
            next_fire=from_iso(row["next_fire"]),
            last_fired=from_iso(row["last_fired"]),
            enabled=bool(row["enabled"]),
        )

    def list(self, include_disabled=True):
        # type: (bool) -> list
        sql = "SELECT * FROM alarms"
        if not include_disabled:
            sql += " WHERE enabled=1"
        sql += " ORDER BY next_fire, id"
        return [self._row(r) for r in self._conn.execute(sql)]

    def get(self, alarm_id):
        row = self._conn.execute(
            "SELECT * FROM alarms WHERE id=?", (alarm_id,)
        ).fetchone()
        return self._row(row) if row else None

    # -- writes -----------------------------------------------------------

    def add(self, spec_text, repeat_text, next_fire, label=None):
        cur = self._conn.execute(
            "INSERT INTO alarms (label, spec, repeat, next_fire, enabled) "
            "VALUES (?,?,?,?,1)",
            (label, spec_text, repeat_text, to_iso(next_fire)),
        )
        return self.get(cur.lastrowid)

    def remove(self, alarm_id):
        # type: (int) -> bool
        cur = self._conn.execute("DELETE FROM alarms WHERE id=?", (alarm_id,))
        return cur.rowcount > 0

    def set_enabled(self, alarm_id, enabled):
        cur = self._conn.execute(
            "UPDATE alarms SET enabled=? WHERE id=?",
            (1 if enabled else 0, alarm_id),
        )
        return cur.rowcount > 0

    def record_fire(self, alarm_id, fired_at, next_fire):
        """Mark an alarm as fired and reschedule (or drop) it.

        BEGIN IMMEDIATE so a concurrent `alarm add` cannot interleave between
        our read and our write.
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if next_fire is None:
                self._conn.execute("DELETE FROM alarms WHERE id=?", (alarm_id,))
            else:
                self._conn.execute(
                    "UPDATE alarms SET last_fired=?, next_fire=? WHERE id=?",
                    (to_iso(fired_at), to_iso(next_fire), alarm_id),
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def reschedule(self, alarm_id, next_fire):
        self._conn.execute(
            "UPDATE alarms SET next_fire=? WHERE id=?",
            (to_iso(next_fire), alarm_id),
        )
