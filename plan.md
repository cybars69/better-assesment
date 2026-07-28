# CLI Alarm Clock — Implementation Plan

## Context

We want an alarm clock that is *only* a CLI: no web UI, no server, no third-party packages —
Python standard library only. Target `/Users/cybars69/Assessments/better`, currently empty.

The original framing was "no database," but `sqlite3` ships in the standard library, so it costs
nothing in dependencies and hands us locking, atomic commit, crash-safety, and ID allocation for
free — all of which a JSON file would have meant writing by hand. That's the storage choice.

The defining constraint is **"adjustable without waiting in real time."** An alarm clock is the
worst possible thing to test naively: a 6-hour scenario takes 6 hours. So time is not read from
`datetime.now()` at the point of use anywhere. It comes from an injected `Clock` object. That one
decision is what makes the whole thing testable in milliseconds, and it's the same mechanism that
powers the `--speed`/`--now` demo flags.

Target: **Python 3.9+** (system `python3` is 3.9.6). No `match`, no `X | Y` runtime annotations,
no `datetime.UTC`, no `tomllib`.

## Decisions: cheap vs. expensive

| # | Decision | Cheap | Expensive | Chosen |
|---|---|---|---|---|
| 1 | Process model | Foreground blocking process | Detached daemon + unix-socket client | **Foreground `alarm run`**, schedule persisted so it survives restarts |
| 2 | Storage | JSON + hand-rolled `flock` and atomic rename | Postgres/server DB | **`sqlite3`** — stdlib, and it already solves locking, atomicity, and IDs |
| 3 | Time source | Call `datetime.now()` inline | Full virtual event-loop simulator | **Injected `Clock`** — Real / Scaled / Fake |
| 4 | Timezones | Naive local | `zoneinfo`-aware, explicit gap/fold policy | **Naive local** (chosen; costs below) |
| 5 | Waiting | One `sleep(delta)` | Async event loop | **0.5 s tick loop** + clock-jump detection |
| 6 | Ringing | `\a` BEL only | Bundled audio asset | **Probe chain**: platform player → BEL → text |
| 7 | Snooze input | Blocking `input()` | Full curses TUI | **cbreak + `select`** on stdin, non-tty auto-dismiss |
| 8 | Alarm IDs | List index | UUID | **`INTEGER PRIMARY KEY AUTOINCREMENT`** — never reused after delete |
| 9 | Tests | Manual | Property-based / hypothesis | **`unittest` + `FakeClock`**, zero real sleeps |
| 10 | Seeing schedule edits | Re-read the DB every tick | `inotify`/`kqueue` watch on the DB file | **Cached snapshot, refreshed every `--refresh` s** (default 15) |

### What decision #4 (naive local time) actually costs

Two days a year, and I want it written down rather than discovered:

- **Spring forward** — `02:30` does not exist on the transition day. Python won't error; it
  silently produces a bogus offset. *Mitigation (free):* the due check is `now >= target`, never
  `now == target`, so the alarm fires the moment the clock lands on 03:00. Late by up to an hour,
  never lost.
- **Fall back** — `01:30` occurs twice, so a naive comparison can fire the same alarm twice.
  *Mitigation (cheap):* per-alarm `last_fired` with a dedupe window; an alarm cannot re-fire
  within 90 s. This also absorbs NTP steps and resume-from-suspend jitter.

With those two mitigations, naive local is wrong only in *lateness*, never in *lost or duplicated*
alarms. All of it lives in `timespec.py` + the due-check in `scheduler.py`, so swapping in
`zoneinfo` later touches two files and no callers.

## Layout

```
alarm/
  __main__.py     # python -m alarm
  cli.py          # argparse subcommands, exit codes
  timespec.py     # parsing + next_occurrence() — pure functions, no I/O, no clock
  clock.py        # Clock / RealClock / ScaledClock / FakeClock
  scheduler.py    # tick loop, due detection, grace + dedupe policy
  ringer.py       # sound backend probe chain
  console.py      # tty detection, cbreak keypress, countdown render
  store.py        # sqlite3 persistence, schema + migrations
plan.md           # this document, committed alongside the code
tests/
  test_timespec.py  test_scheduler.py  test_store.py  test_ringer.py
```

## Modules

### `clock.py` — the keystone

```python
class Clock:            # ABC
    def now(self) -> datetime      # wall clock, for "is 07:00 yet"
    def monotonic(self) -> float   # for measuring intervals
    def sleep(self, seconds)

RealClock                          # time.time / time.monotonic / time.sleep
ScaledClock(base, speed, origin)   # powers --speed 60 and --now 06:59:50
FakeClock(start)                   # .advance(s); sleep() jumps instantly, records the call
```

`ScaledClock` and `FakeClock` share the interface, so the demo flags are exercised by the test
suite for free. **Nothing outside this module may import `time` or call `datetime.now()`.**

### `timespec.py` — pure, therefore trivially testable

`parse(text) -> Spec` and `next_occurrence(spec, now) -> datetime`. No clock access; `now` is an
argument. Accepts:

- `07:00`, `7:00`, `07:00:30`, `7pm`, `7:30am`
- `+90m`, `+2h`, `+1h30m`, `+45s`
- `2026-07-29 06:30`, `tomorrow 07:00`
- repeat: `daily`, `weekdays`, `weekends`, `mon,wed,fri`

Parser edge cases to cover explicitly:

- `25:00`, `07:60`, `-1:00` → reject with a usable message, exit 2
- `12:00am` = midnight, `12:00pm` = noon (the classic inversion bug — direct test)
- Time equal to *right now* → schedule for tomorrow, not instant fire
- Time earlier today → roll to tomorrow
- `+0m` → reject
- `+99999d` → `OverflowError` past `datetime.max`; catch and reject
- Unicode digits: `int("٧")` succeeds in Python. Match on explicit `[0-9]` regex, not `.isdigit()`
- `mon,mon` dedupes; empty day list rejects
- Feb 29 / month-end for dated alarms

### `scheduler.py` — the loop

- Tick every `min(0.5s, time_to_next)`. **Never one long `sleep(delta)`** — a 6-hour sleep is
  unresponsive to Ctrl-C, doesn't survive laptop suspend, and doesn't notice the clock changing.
- **Clock-jump detection:** each tick, compare the wall-clock delta against the monotonic delta.
  Divergence beyond a threshold means resume-from-suspend or an NTP step → log it and recompute
  all next-fire times.
- **Grace window** (`--grace`, default 3600 s): an alarm that came due while the machine was
  asleep fires immediately *if* it's late by less than grace; otherwise it's reported as missed
  rather than screaming at you at 3 p.m. `--grace 0` disables the cutoff.
- **Dedupe:** `last_fired` per alarm, 90 s window (see DST note above).
- **Schedule refresh** (`--refresh`, default 15 s): the tick and the database
  read are deliberately decoupled. Reading on every tick meant two queries a
  second forever; caching the snapshot drops an idle `run` to two a minute
  while keeping firing punctual. Staleness is measured on the *monotonic*
  clock so a clock step neither wedges the cache nor stampedes reloads. The
  cache is invalidated on every write we make. Cost: a newly added alarm can
  go unnoticed for up to `--refresh` seconds. Alarms already cached are never
  delayed, and deletions are caught immediately by the per-alarm re-read in
  `poll()`. `--refresh 0` restores read-every-tick.
- Repeating alarms reschedule *after* dismissal, computed from the scheduled time, not from
  "now" — otherwise a snoozed daily alarm drifts later every day.

### `ringer.py` — never crash on a headless box

Probe with `shutil.which()`, first hit wins:
`afplay` (macOS, verify the system sound file exists) → `paplay` → `aplay` → `winsound.Beep`
(guarded import) → BEL to **stderr** (so piping stdout doesn't swallow it) → plain printed banner.

- `subprocess.Popen`, not `run` — the ring loop must stay responsive to a dismiss keypress.
- Kill and reap the child on dismiss/snooze, in a `finally`. Otherwise audio keeps playing after
  the process exits.
- Swallow `OSError`/`FileNotFoundError` per backend and fall through to the next.
- `alarm test` subcommand rings immediately so you can confirm audio works before trusting it.

### `console.py` — restore the terminal, always

- Check `stdin.isatty()` and `stdout.isatty()` **separately**.
- Raw input via `termios.tcgetattr` + `tty.setcbreak` + `select.select` for non-blocking keys
  (`s` snooze, `Enter`/`q` dismiss).
- Restore `termios` state in `finally` **and** on SIGINT/SIGTERM/SIGTSTP. A crash that leaves the
  terminal in cbreak mode is the worst failure mode in this whole program — the user's shell is
  broken after we exit.
- Non-tty (cron, piped, `nohup`): skip raw mode entirely, auto-dismiss after `--max-ring`
  (default 120 s) so we never wedge forever.
- `\r` countdown only when stdout is a tty.

### `store.py` — `sqlite3`, stdlib

Using SQLite deletes most of what the JSON version would have had to hand-roll: locking,
atomic commit, crash-safety, and ID allocation are all the engine's problem now.

- `$XDG_CONFIG_HOME/cli-alarm/alarms.db`, else `~/.config/cli-alarm/alarms.db`.
- Schema:
  ```sql
  CREATE TABLE alarms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    label       TEXT,
    spec        TEXT NOT NULL,     -- raw user text, e.g. "07:00"
    repeat      TEXT,              -- NULL | daily | weekdays | "mon,wed,fri"
    next_fire   TEXT NOT NULL,     -- ISO-8601 local, naive
    last_fired  TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1
  );
  ```
- **Store datetimes as ISO-8601 text, converted explicitly.** Do *not* use the implicit
  `datetime` adapters — they're deprecated as of 3.12 and emit warnings. One `to_iso`/`from_iso`
  pair at the storage boundary.
- Versioning via `PRAGMA user_version`, set from the first release, with a migration dispatch
  even though v1 is a no-op.
- `PRAGMA journal_mode=WAL` (a long-running `alarm run` holds a connection while `alarm add` writes)
  and `PRAGMA busy_timeout=5000` so concurrent CLI calls block briefly instead of raising
  `database is locked`.
- `isolation_level=None` + explicit `BEGIN IMMEDIATE` for read-modify-write, so two simultaneous
  `alarm add` calls serialize properly rather than racing inside a deferred transaction.
- Corruption: catch `sqlite3.DatabaseError` on open and on `PRAGMA integrity_check`; rename to
  `alarms.db.corrupt-<ts>`, warn, recreate. Never let one bad file break every future invocation.
- Tests point at `:memory:` or a `tmp_path` file — no touching the user's real DB.

Costs worth naming: SQLite means the alarm list is no longer hand-editable in a text editor, and
`sqlite3` on some minimal/self-built Python installs is absent. Guard the import at startup with a
clear error rather than a raw `ImportError` traceback.

### `cli.py`

`add` · `list` · `rm` · `enable` · `disable` · `run` · `test`.
Global: `--db`, `--now`, `--speed`, `--bell`, `--max-ring`.
`run` adds: `--grace`, `--snooze`, `--tick`.
Exit codes: `0` ok · `1` runtime error · `2` bad usage · `130` SIGINT · `143` SIGTERM.

Ctrl-C during a ring stops the noise, restores the terminal, and quits (130) —
it is not a quiet "dismiss this one and carry on".

## Edge cases the tests must pin

| Case | Expected |
|---|---|
| Alarm time already passed today | Rolls to tomorrow |
| Alarm set for exactly "now" | Tomorrow, not instant fire |
| Machine suspended past the alarm, late < grace | Fires on wake, reports lateness |
| Machine suspended past the alarm, late > grace | Marked missed, does not ring |
| System clock stepped forward/backward | Jump detected, times recomputed, no double-fire |
| Spring-forward gap | Fires at first real instant after the gap |
| Fall-back repeat | Fires once — dedupe window blocks the second |
| Two `alarm add` at the same moment | Both persist (`BEGIN IMMEDIATE` + busy_timeout) |
| `alarm add` while `alarm run` holds the DB | Succeeds; run picks it up within `--refresh` (WAL) |
| `alarm rm` of a cached alarm mid-run | Never fires — `poll()` re-reads each alarm before ringing |
| Clock stepped while the cache is warm | No reload stampede; staleness is monotonic-based |
| `alarms.db` corrupt / truncated | Backed up, recreated, warning |
| `rm` then `add` | New alarm gets a fresh id, never the deleted one (AUTOINCREMENT) |
| No audio device / headless | Falls through to BEL, then text; exit 0 |
| stdout piped to a file | Still rings, auto-dismisses at `--max-ring` |
| Ctrl-C mid-ring | Terminal restored, child killed, exit 130 |
| Ctrl-C mid-countdown | Terminal restored, exit 130 |
| SIGTERM at any point | Terminal restored, child killed, exit 143 |
| Snoozed daily alarm | Next day fires at the original time, no drift |
| `rm` a nonexistent id | Exit 1, clear message, file untouched |

## Build order

0. Write this plan to `plan.md` in the project root.
1. `clock.py` + `timespec.py` + their tests — pure logic, no I/O, the whole testability story.
2. `store.py` + tests — schema, ISO conversion, concurrency, corruption recovery.
3. `scheduler.py` + tests — driven entirely by `FakeClock`; suspend/jump/grace/dedupe cases.
4. `ringer.py` + `console.py` — the only genuinely platform-dependent code, isolated to last.
5. `cli.py` wiring + exit codes.

## Verification

```bash
python3 -m unittest discover -s tests -v    # full suite, no real sleeps, must run in < 1s
python3 -m alarm add 07:00 --repeat weekdays
python3 -m alarm list
python3 -m alarm test                        # confirm audio backend works
python3 -m alarm run --now 06:59:50 --speed 60   # ring in ~10 real seconds
python3 -m alarm run --now 06:59:50 --speed 60 | cat   # non-tty path, auto-dismiss

# concurrency check: add while run holds the DB
python3 -m alarm run &   ; python3 -m alarm add 08:00   # must not raise "database is locked"
```

Suite runtime under one second is the acceptance criterion for "adjustable without waiting" — if
any test sleeps for real, the clock injection has a hole in it.

Manual checks that can't be automated: real audio output, and that the terminal is sane after
Ctrl-C during a ring (`stty -a` should show `echo` restored).
