# Development log

The full conversation that produced this project, from the opening request to
the last change. Kept because the *reasoning* behind the design — especially
the decisions that were deliberately made cheap — is worth more than the diff.

Assistant turns are summarised; user turns are verbatim.

---

## 1. The brief

> Today, we are building an alarm clock totally as a CLI rather than any UI. So
> there is no web UI, no database, nothing. Uh, we are planning to build it in
> Python. Uh, I want to use the standard library preferably without any exports
> or imports from any third party software, and it should be adjustable without
> waiting in real time. Let's build a plan to actually get it done in terms of
> the edge cases that might happen. And for each decision that is taken, let's
> decide between what is the cheap one and what is the expensive one in terms of
> implementation.

The directory was empty, so this was greenfield. Checked the environment first:
Python 3.9.6 (system) and 3.11 (homebrew), with `zoneinfo`, `tty`, `termios`
and `select` all present.

One check turned out to matter a lot:

```
$ python3 -c "from zoneinfo import ZoneInfo; import datetime;
              print(datetime.datetime(2026,3,8,2,30,tzinfo=ZoneInfo('America/New_York')))"
2026-03-08 02:30:00-05:00
```

`2026-03-08 02:30` **does not exist** in New York — it is inside the
spring-forward gap. Python does not raise; it silently hands back a bogus
`-05:00` offset. That set the tone for the timezone decision below.

## 2. Four questions that changed the shape of the code

Rather than guess, four decisions were put to the user.

| Question | Answer |
|---|---|
| How much of an alarm clock? | **Multi-alarm, persisted** (`add`/`list`/`rm`/`run`) |
| What does "adjustable without waiting" mean? | **Injectable fake clock for tests** *and* **`--speed`/`--now` demo flags** |
| Timezone rigour? | **Naive local time** (the cheap option, chosen knowingly) |
| How should it ring? | **Fallback chain**: platform audio → terminal bell → text |

The timezone answer is the interesting one. The expensive option — `zoneinfo`
with explicit gap and fold policy — was recommended and declined. Rather than
just accept the bug, two mitigations were designed that cost nothing:

- The due check is `now >= target`, never `now == target`. An alarm inside the
  spring-forward gap fires the moment the clock lands on 03:00 instead of
  vanishing.
- A per-alarm `last_fired` dedupe window stops the fall-back hour (01:30
  happening twice) from double-firing.

Net result: naive local time is wrong only in *lateness*, never in *lost or
duplicated* alarms. Both cases are pinned by tests. See `plan.md`.

## 3. The plan, and a course correction

A full plan was written with a cheap-vs-expensive table for every decision.
The user rejected the first version:

> Paste the plan into the @plan.md file. for the storage, choose sqlite since it
> is STL only.

Correct call, and it simplified things rather than complicating them. The
original plan had a JSON file with hand-rolled `flock`, atomic
tmp-file-plus-`os.replace` writes, corruption recovery and a manual ID counter.
`sqlite3` is standard library, so it costs nothing in dependencies and hands
over locking, atomic commit, crash-safety and ID allocation. All of that
hand-rolled code was deleted from the plan before it was ever written.

The plan was revised to SQLite (WAL, `BEGIN IMMEDIATE`, `PRAGMA user_version`,
explicit ISO-8601 datetime conversion because the implicit adapters are
deprecated from 3.12) and approved.

## 4. Implementation

Eight modules. The keystone is `clock.py`: nothing else in the package calls
`datetime.now()` or `time.sleep()`. `RealClock`, `ScaledClock` and `FakeClock`
share one interface, which means the `--speed` demo flag is not a special code
path — it is covered by the same tests as the fake clock.

### Bugs the process actually caught

Four real defects, found by writing the tests rather than by reading the code:

1. **`tomorrow 07:00` at 06:00 returned *today* at 07:00.** The sentinel path
   never forced the day forward.

2. **Suspend detection was self-defeating.** The loop reset its
   wall-vs-monotonic baseline after each `sleep()` — which erased the exact
   divergence it existed to detect, because suspending *happens during* the
   sleep. Drift is now measured across the whole iteration, including the nap.

3. **A snooze shorter than the 90-second dedupe window was silently
   swallowed.** Snoozing wrote `last_fired`, so the dedupe check then ate the
   re-ring. It now uses `reschedule()` and leaves `last_fired` alone.

4. **SIGTERM exited 130** — SIGINT's code. Now 143.

Two test failures along the way were the *test's* fault, not the code's, and
were fixed as such: an assertion of `"in 1h"` when the scaled clock had
legitimately advanced a few real milliseconds past 06:00 (so it correctly read
`59m 59s`), and an off-by-one tick in an expected reload count.

### Verification beyond unit tests

- **A real pty** drives the interactive path: `s` snoozes, the alarm re-rings,
  Enter dismisses, and `ECHO`/`ICANON` are confirmed restored on exit. The
  daily alarm rescheduled to the next day at 07:00:00 despite two snoozes,
  proving no drift.
- **Signals via `subprocess`** — zsh sets `SIG_IGN` on background jobs, so
  `kill -INT` from a shell script proves nothing. SIGINT → 130, SIGTERM → 143.
- **Concurrency**: `add` and `rm` both succeed while `run` holds the database.
- **Corruption**: a garbage file is quarantined to `.corrupt-<timestamp>` and
  recreated.
- Clean on Python 3.9 and 3.11, no `sqlite3` deprecation warnings under
  `-W error`.

What was *not* verified: actual audio output. The backend detects correctly
(`afplay` with a system sound) and the fallback chain is unit-tested, but no
sound was played on the user's machine unprompted. `alarm test` covers it.

## 5. README

> add a readme.md a root for instructions

Written, and every command it documents was then executed to confirm the
instructions are accurate — including the headline `--now`/`--speed` demo.

## 6. Reading the database on an interval

> in the run loop, add option of reading the alarms from the DB every 15s

Worth recording what this turned out to be, because the request and the reality
differed. The loop was *already* re-reading the database — `_due()` and
`next_deadline()` each called `store.list()` on every 0.5 s tick, so an idle
`run` was issuing **two queries a second, forever**. Nothing was missing.

So the change is not "add a refresh that wasn't there". It is *decoupling* the
read cadence from the tick and slowing it down: a cached snapshot with a
configurable `--refresh` (default 15 s). Idle cost drops from ~2 queries/second
to ~2/minute, while the tick stays short so firing is punctual and Ctrl-C stays
responsive.

Correctness details that mattered:

- Staleness is measured on the **monotonic** clock, so a clock step neither
  wedges the cache nor stampedes reloads.
- The cache is invalidated on every write the scheduler makes.
- **Deletions are honoured immediately** regardless of `--refresh`, because
  `poll()` already re-read each alarm individually before ringing. An alarm
  removed by another process never fires off a warm cache.

The tradeoff, stated plainly: a *newly added* alarm can go unnoticed for up to
`--refresh` seconds. Alarms already cached are never delayed — there is a test
asserting sub-second lateness with `refresh=600`.

Verified end-to-end with genuinely separate processes: `run` started against an
**empty** database, a separate `alarm add` wrote to it mid-flight, and the
alarm fired.

## 7. Publishing

> use gh cli to create public repository, set as the remote for this (use ssh
> link please). and commit and push the entire thing. add a gitignore file to
> this obviously before pushing things. and before pushing, export this
> conversation into another md file in the repository

Which produced this file, the `.gitignore` (notably ignoring `*.db` and the WAL
sidecars — alarm databases are user state, never source), and the initial push.

---

## Where things ended up

157 tests, well under a second. That is the deliverable, not a nice-to-have: no
test sleeps for real, so scenarios spanning simulated days run in milliseconds.
If the suite ever starts taking measurable wall time, something has begun
calling `time.sleep()` or `datetime.now()` directly and the clock injection has
a hole in it.

`plan.md` holds the cheap-vs-expensive table for all ten decisions and the
edge-case matrix the tests pin down.
