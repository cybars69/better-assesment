"""Command line entry point."""

from __future__ import annotations

import argparse
import signal
import sys
from datetime import datetime

from . import console, scheduler, timespec
from .clock import RealClock, ScaledClock
from .ringer import Ringer
from .store import Store, StoreError

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_INTERRUPT = 130
EXIT_TERMINATED = 143


class Terminated(Exception):
    """SIGTERM. Distinct from Ctrl-C so the exit code is honest."""

# How often we look for a keypress while ringing. Real seconds, independent
# of --speed, because it is bounded by human reaction time.
_KEY_POLL = 0.15


class Usage(Exception):
    """Bad input from the user -> exit 2."""


def _parse_now(text):
    """--now accepts a full ISO timestamp or a bare time (meaning today)."""
    text = text.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        today = datetime.now()
        return today.replace(hour=parsed.hour, minute=parsed.minute,
                             second=parsed.second, microsecond=0)
    raise Usage("cannot parse --now %r (try 06:59:50 or 2026-07-29T06:59:50)"
                % text)


def build_clock(args):
    if args.now is None and args.speed == 1.0:
        return RealClock()
    origin = _parse_now(args.now) if args.now else datetime.now()
    if args.speed <= 0:
        raise Usage("--speed must be greater than 0")
    return ScaledClock(origin, args.speed)


# -- commands -------------------------------------------------------------

def cmd_add(args, store, clock, display):
    try:
        spec = timespec.parse(args.spec, args.repeat)
        when = timespec.next_occurrence(spec, clock.now())
    except timespec.SpecError as exc:
        raise Usage(str(exc))
    if when is None:
        raise Usage("%s is already in the past" % args.spec)

    alarm = store.add(args.spec, args.repeat, when, args.label)
    display.line("added %s -> %s (%s)" % (
        alarm.describe(),
        when.strftime("%a %Y-%m-%d %H:%M:%S"),
        console.format_duration((when - clock.now()).total_seconds()),
    ))
    return EXIT_OK


def cmd_list(args, store, clock, display):
    alarms = store.list()
    if not alarms:
        display.line("no alarms set")
        return EXIT_OK
    now = clock.now()
    for alarm in alarms:
        delta = (alarm.next_fire - now).total_seconds()
        away = ("in " + console.format_duration(delta)) if delta > 0 else "due"
        display.line("%-32s %s  (%s)" % (
            alarm.describe(),
            alarm.next_fire.strftime("%a %Y-%m-%d %H:%M:%S"),
            away,
        ))
    return EXIT_OK


def cmd_rm(args, store, clock, display):
    status = EXIT_OK
    for alarm_id in args.ids:
        if store.remove(alarm_id):
            display.line("removed alarm #%d" % alarm_id)
        else:
            display.line("no alarm #%d" % alarm_id)
            status = EXIT_ERROR
    return status


def cmd_toggle(args, store, clock, display, enabled):
    status = EXIT_OK
    for alarm_id in args.ids:
        if store.set_enabled(alarm_id, enabled):
            display.line("alarm #%d %s" % (
                alarm_id, "enabled" if enabled else "disabled"))
        else:
            display.line("no alarm #%d" % alarm_id)
            status = EXIT_ERROR
    return status


def cmd_test(args, store, clock, display):
    ringer = Ringer(force_bell=args.bell)
    display.line("ringing via %s for %.0fs -- press any key to stop"
                 % (ringer.describe(), args.max_ring))
    try:
        with console.raw_mode() as interactive:
            deadline = clock.monotonic() + args.max_ring
            while clock.monotonic() < deadline:
                if ringer.poll_done():
                    ringer.start()
                if interactive and console.read_key(_KEY_POLL) is not None:
                    break
                if not interactive:
                    clock.sleep(_KEY_POLL)
    finally:
        ringer.stop()
    display.line("done")
    return EXIT_OK


# -- run ------------------------------------------------------------------

def make_ring_handler(args, clock, display):
    """Returns the callback the scheduler invokes when an alarm comes due."""

    def ring(alarm, scheduled, late):
        ringer = Ringer(force_bell=args.bell)
        label = alarm.label or alarm.spec_text
        banner = "*** ALARM: %s (%s)" % (label, scheduled.strftime("%H:%M:%S"))
        if late > 1:
            banner += " -- %s late" % console.format_duration(late)
        display.line(banner)

        if console.stdin_is_tty():
            display.line("    [enter/q] dismiss   [s] snooze %s"
                         % console.format_duration(args.snooze))
        outcome = (scheduler.DISMISS, None)
        try:
            with console.raw_mode() as interactive:
                console.drain_input()
                deadline = clock.monotonic() + args.max_ring
                while clock.monotonic() < deadline:
                    if ringer.poll_done():
                        ringer.start()
                    if not interactive:
                        # No keyboard (cron, piped, nohup): ring out the
                        # clock rather than wedging forever.
                        clock.sleep(_KEY_POLL)
                        continue
                    key = console.read_key(_KEY_POLL)
                    if key is None:
                        continue
                    if key.lower() == "s":
                        outcome = (scheduler.SNOOZE, args.snooze)
                        break
                    if key in ("\r", "\n", "q", "Q", " "):
                        break
                else:
                    display.line("    (no response after %s -- dismissed)"
                                 % console.format_duration(args.max_ring))
        finally:
            # Runs on Ctrl-C too, so the noise stops and the terminal is
            # restored on the way out. The interrupt itself keeps
            # propagating: Ctrl-C means quit, not just "dismiss this one".
            ringer.stop()
        return outcome

    return ring


def make_event_handler(args, clock, display):
    def on_event(kind, **kw):
        if kind == "tick":
            deadline = kw.get("deadline")
            if deadline is None:
                display.status("no alarms set -- waiting")
            else:
                remaining = (deadline - kw["now"]).total_seconds()
                display.status("next alarm %s (in %s)" % (
                    deadline.strftime("%a %H:%M:%S"),
                    console.format_duration(remaining),
                ))
        elif kind == "missed":
            display.line("missed: %s was due %s ago (past the %s grace window)"
                         % (kw["alarm"].describe(),
                            console.format_duration(kw["late"]),
                            console.format_duration(args.grace)))
        elif kind == "snooze":
            display.line("    snoozed until %s"
                         % kw["until"].strftime("%H:%M:%S"))
        elif kind == "clock_jump":
            display.line("note: system clock moved %+.0fs relative to elapsed "
                         "time (suspend, or the clock was set)" % kw["drift"])
        elif kind == "expired":
            display.line("    alarm #%d done, removed" % kw["alarm"].id)
        elif kind == "error":
            display.line("error on alarm #%d: %s"
                         % (kw["alarm"].id, kw["message"]))
    return on_event


def cmd_run(args, store, clock, display):
    if args.snooze <= 0:
        raise Usage("--snooze must be greater than 0")
    if args.tick <= 0:
        raise Usage("--tick must be greater than 0")
    if args.refresh < 0:
        raise Usage("--refresh cannot be negative (0 re-reads every tick)")

    engine = scheduler.Scheduler(
        store=store,
        clock=clock,
        ring=make_ring_handler(args, clock, display),
        tick=args.tick,
        grace=args.grace,
        refresh=args.refresh,
        on_event=make_event_handler(args, clock, display),
    )

    def handle_term(signum, frame):
        engine.stop()
        raise Terminated

    previous = signal.signal(signal.SIGTERM, handle_term)
    display.line("watching %d alarm(s); Ctrl-C to quit"
                 % len(store.list(include_disabled=False)))
    try:
        engine.run(max_ticks=args.max_ticks)
    finally:
        display.clear()
        signal.signal(signal.SIGTERM, previous)
    return EXIT_OK


# -- wiring ---------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="alarm",
        description="A command line alarm clock. Standard library only.",
    )
    parser.add_argument("--db", default=None,
                        help="path to the alarm database "
                             "(default ~/.config/cli-alarm/alarms.db)")
    parser.add_argument("--now", default=None,
                        help="pretend the current time is this, e.g. 06:59:50")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="run the clock this many times faster than "
                             "reality (default 1)")
    parser.add_argument("--bell", action="store_true",
                        help="skip audio players and use the terminal bell")
    parser.add_argument("--max-ring", type=float, default=120.0,
                        metavar="SECONDS",
                        help="give up ringing after this long (default 120)")

    subs = parser.add_subparsers(dest="command")

    add = subs.add_parser("add", help="add an alarm")
    add.add_argument("spec", help="07:00, 7:30am, +90m, 2026-07-29 06:30")
    add.add_argument("--repeat", default=None,
                     help="daily | weekdays | weekends | mon,wed,fri")
    add.add_argument("--label", default=None, help="what it is for")
    add.set_defaults(func=cmd_add)

    listing = subs.add_parser("list", help="show all alarms")
    listing.set_defaults(func=cmd_list)

    remove = subs.add_parser("rm", help="delete alarms by id")
    remove.add_argument("ids", nargs="+", type=int)
    remove.set_defaults(func=cmd_rm)

    enable = subs.add_parser("enable", help="re-enable alarms by id")
    enable.add_argument("ids", nargs="+", type=int)
    enable.set_defaults(func=lambda a, s, c, d: cmd_toggle(a, s, c, d, True))

    disable = subs.add_parser("disable", help="disable alarms by id")
    disable.add_argument("ids", nargs="+", type=int)
    disable.set_defaults(func=lambda a, s, c, d: cmd_toggle(a, s, c, d, False))

    run = subs.add_parser("run", help="watch the schedule and ring")
    run.add_argument("--grace", type=float, default=3600.0, metavar="SECONDS",
                     help="do not ring for alarms more than this late; "
                          "0 always rings (default 3600)")
    run.add_argument("--snooze", type=float, default=540.0, metavar="SECONDS",
                     help="snooze length (default 540 = 9 minutes)")
    run.add_argument("--tick", type=float, default=0.5, metavar="SECONDS",
                    help="polling interval (default 0.5)")
    run.add_argument("--refresh", type=float, default=15.0, metavar="SECONDS",
                     help="how often to re-read alarms from the database, "
                          "picking up changes made by other invocations; "
                          "0 re-reads every tick (default 15)")
    run.add_argument("--max-ticks", type=int, default=None,
                     help=argparse.SUPPRESS)
    run.set_defaults(func=cmd_run)

    test = subs.add_parser("test", help="ring right now to check audio")
    test.set_defaults(func=cmd_test)

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE

    display = console.Display()
    store = None
    try:
        clock = build_clock(args)
        store = Store(args.db)
        return args.func(args, store, clock, display)
    except Usage as exc:
        sys.stderr.write("alarm: %s\n" % exc)
        return EXIT_USAGE
    except timespec.SpecError as exc:
        sys.stderr.write("alarm: %s\n" % exc)
        return EXIT_USAGE
    except StoreError as exc:
        sys.stderr.write("alarm: %s\n" % exc)
        return EXIT_ERROR
    except KeyboardInterrupt:
        display.clear()
        sys.stderr.write("\ninterrupted\n")
        return EXIT_INTERRUPT
    except Terminated:
        display.clear()
        sys.stderr.write("\nterminated\n")
        return EXIT_TERMINATED
    finally:
        if store is not None:
            store.close()
