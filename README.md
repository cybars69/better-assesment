# alarm

A command line alarm clock. No web UI, no server, no third-party packages —
Python standard library only.

Requires **Python 3.9+**. Nothing to install.

```bash
git clone <this repo> && cd better
python3 -m alarm --help
```

Optionally, save yourself the `-m`:

```bash
alias alarm='python3 -m alarm'
```

## Quick start

```bash
alarm add 07:00 --repeat weekdays --label "wake up"
alarm add +90m --label "tea"
alarm list
alarm run                      # blocks, rings when due, Ctrl-C to quit
```

`add` writes the alarm and exits. `run` is what actually rings — leave it in a
terminal, or under `tmux`/`nohup`. Alarms live in a SQLite file, so they
survive closing the terminal and rebooting; only the ringing needs `run` open.

## Setting alarms

| Format | Example | Meaning |
|---|---|---|
| 24-hour | `07:00`, `7:00`, `06:30:15` | next time it is that o'clock |
| 12-hour | `7pm`, `7:30am`, `12:00am` | `12am` is midnight, `12pm` is noon |
| Relative | `+90m`, `+2h`, `+1h30m`, `+45s` | that long from now |
| Dated | `2026-07-29 06:30` | a specific day, one shot |
| Tomorrow | `tomorrow 07:00` | always the next day |

A bare time that has already passed today rolls to tomorrow. A time equal to
*right now* also goes to tomorrow, rather than ringing instantly.

`--repeat` takes `daily`, `weekdays`, `weekends`, or a day list like
`mon,wed,fri`. Relative and dated alarms cannot repeat.

## Commands

```bash
alarm add SPEC [--repeat R] [--label L]   # schedule one
alarm list                                # all alarms, with time remaining
alarm rm ID [ID...]                       # delete
alarm disable ID / alarm enable ID        # keep it, skip it
alarm run                                 # watch the schedule and ring
alarm test                                # ring right now, to check audio
```

While an alarm is ringing: **`s`** snoozes, **`Enter`**/`q` dismisses, **Ctrl-C**
stops the noise and quits. If nothing has a keyboard attached — cron, a pipe,
`nohup` — it rings for `--max-ring` seconds and dismisses itself rather than
wedging forever.

## Options

Global:

| Flag | Default | What it does |
|---|---|---|
| `--db PATH` | `~/.config/cli-alarm/alarms.db` | where alarms are stored |
| `--now TIME` | real clock | pretend the current time is this |
| `--speed N` | `1` | run the clock N times faster than reality |
| `--bell` | off | skip audio players, use the terminal bell |
| `--max-ring SECONDS` | `120` | give up ringing after this long |

`run` also takes:

| Flag | Default | What it does |
|---|---|---|
| `--grace SECONDS` | `3600` | do not ring for alarms later than this; `0` always rings |
| `--snooze SECONDS` | `540` | snooze length (9 minutes) |
| `--tick SECONDS` | `0.5` | how often to check whether something is due |
| `--refresh SECONDS` | `15` | how often to re-read the database; `0` re-reads every tick |

Exit codes: `0` ok · `1` runtime error · `2` bad usage · `130` Ctrl-C ·
`143` SIGTERM.

## Trying it without waiting until 7am

`--now` and `--speed` drive a scaled clock, so you can watch a real alarm fire
on demand:

```bash
alarm --now 06:00 add 07:00 --label "wake up"
alarm --now 06:59:50 --speed 60 run
```

One real second becomes one simulated minute, so 07:00 arrives in about ten
seconds and rings for real.

## Behaviour worth knowing

**Alarms are not lost when the machine sleeps.** On wake, anything that came
due fires immediately and tells you how late it was — unless it is later than
`--grace` (an hour by default), in which case it is reported as missed rather
than screaming at you in the afternoon. `--grace 0` always rings.

**Snoozing does not make a repeating alarm drift.** A daily 07:00 alarm
snoozed until 07:27 is still a 07:00 alarm tomorrow.

**You can edit the schedule while `run` is going.** In another terminal,
`alarm add` / `rm` / `disable` just work — SQLite in WAL mode handles the
concurrent write, and `run` re-reads the schedule every `--refresh` seconds
(15 by default) and picks the change up. You do not have to restart it.

`--tick` and `--refresh` are separate on purpose. The tick stays short so
alarms fire punctually and Ctrl-C stays responsive; re-reading the database is
the slower cadence, so an idle `run` does two queries a minute instead of two
a second. The tradeoff: a *newly added* alarm can take up to `--refresh`
seconds to be noticed. Alarms already on the books are never delayed by it,
and a deletion is honoured immediately regardless. Use `--refresh 0` to re-read
on every tick.

**Times are naive local time.** On the two daylight-saving days a year an alarm
can fire up to an hour *late*, but never twice and never not at all. The
spring-forward gap (`02:30` not existing) fires at the first real instant
after the jump; the fall-back repeat is absorbed by a dedupe window. See
`plan.md` for the reasoning and what upgrading to `zoneinfo` would cost.

**Sound degrades instead of failing.** It tries a platform player (`afplay`,
`paplay`, `aplay`, `winsound`), then the terminal bell, then plain text. A
headless box or a missing audio device never takes the process down. Run
`alarm test` to see which backend you get.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

144 tests, well under a second. That is the point, not a coincidence: no test
sleeps for real. Time comes from an injected `Clock`, so scenarios spanning
days of simulated time run in milliseconds. If the suite ever starts taking
measurable wall time, something has begun calling `time.sleep()` or
`datetime.now()` directly and the clock injection has a hole in it.

Layout:

```
alarm/
  cli.py          argparse subcommands, exit codes
  clock.py        Clock / RealClock / ScaledClock / FakeClock
  timespec.py     parsing + next_occurrence -- pure functions, no I/O
  scheduler.py    tick loop, grace, dedupe, clock-jump detection
  store.py        sqlite3 persistence
  ringer.py       audio backend fallback chain
  console.py      tty detection, cbreak keypress, countdown
```

`plan.md` documents the design decisions, each with the cheap and expensive
option that was weighed, and the edge cases the tests pin down.
