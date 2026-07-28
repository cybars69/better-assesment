"""Parsing time specs and computing the next occurrence.

Pure functions only: no clock access, no I/O. ``now`` is always an argument.
That is what lets the whole scheduling story be tested without waiting.

All datetimes here are naive local time. See plan.md for the two days a year
that costs us and how the scheduler absorbs it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

# Explicit [0-9]: int() happily accepts other Unicode decimal digits
# (int("٧") == 7), which would sneak past a .isdigit() check.
_CLOCK_RE = re.compile(
    r"^(?P<h>[0-9]{1,2})"
    r"(?::(?P<m>[0-9]{2}))?"
    r"(?::(?P<s>[0-9]{2}))?"
    r"\s*(?P<ampm>am|pm)?$",
    re.IGNORECASE,
)
_DELAY_RE = re.compile(
    r"^\+\s*(?:(?P<d>[0-9]+)d)?\s*(?:(?P<h>[0-9]+)h)?"
    r"\s*(?:(?P<m>[0-9]+)m)?\s*(?:(?P<s>[0-9]+)s)?$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(r"^(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})[ T](?P<rest>.+)$")

_DAY_NAMES = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}
_DAY_ORDER = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_FULL_NAMES = {
    "mon": "monday", "tue": "tuesday", "wed": "wednesday", "thu": "thursday",
    "fri": "friday", "sat": "saturday", "sun": "sunday",
}

TIME_OF_DAY = "time_of_day"
DELAY = "delay"
ABSOLUTE = "absolute"


class SpecError(ValueError):
    """Bad user input. The CLI turns this into exit code 2."""


class Spec(object):
    __slots__ = ("kind", "raw", "hour", "minute", "second", "delta", "when", "days")

    def __init__(self, kind, raw, hour=None, minute=None, second=None,
                 delta=None, when=None, days=None):
        self.kind = kind
        self.raw = raw
        self.hour = hour
        self.minute = minute
        self.second = second
        self.delta = delta
        self.when = when
        self.days = days  # frozenset of weekday ints, or None

    def __repr__(self):
        return "Spec(%s, %r)" % (self.kind, self.raw)

    def __eq__(self, other):
        if not isinstance(other, Spec):
            return NotImplemented
        return all(getattr(self, f) == getattr(other, f) for f in self.__slots__)


def parse_repeat(text):
    # type: (str) -> frozenset
    """'daily' | 'weekdays' | 'weekends' | 'mon,wed,fri' -> weekday ints."""
    if text is None:
        return None
    key = text.strip().lower()
    if not key:
        raise SpecError("empty repeat spec")
    if key == "daily":
        return frozenset(range(7))
    if key == "weekdays":
        return frozenset(range(5))
    if key == "weekends":
        return frozenset([5, 6])

    days = set()
    for part in key.split(","):
        part = part.strip()
        if not part:
            raise SpecError("empty day in repeat spec %r" % text)
        # Accept 'mon' and 'monday', but not 'monsoon'.
        short = part[:3]
        if short not in _DAY_NAMES or part not in (short, _FULL_NAMES[short]):
            raise SpecError(
                "unknown day %r (use mon,tue,wed,thu,fri,sat,sun, "
                "or daily/weekdays/weekends)" % part
            )
        days.add(_DAY_NAMES[short])  # duplicates collapse naturally
    if not days:
        raise SpecError("repeat spec %r selects no days" % text)
    return frozenset(days)


def format_repeat(days):
    # type: (frozenset) -> str
    if not days:
        return "once"
    if days == frozenset(range(7)):
        return "daily"
    if days == frozenset(range(5)):
        return "weekdays"
    if days == frozenset([5, 6]):
        return "weekends"
    return ",".join(_DAY_ORDER[d] for d in sorted(days))


def _parse_clock(text, raw):
    """'07:00', '7:30am', '7pm', '06:30:15' -> (hour, minute, second)."""
    match = _CLOCK_RE.match(text.strip())
    if not match:
        raise SpecError("cannot parse time %r" % raw)

    hour = int(match.group("h"))
    minute = int(match.group("m") or 0)
    second = int(match.group("s") or 0)
    ampm = match.group("ampm")

    if ampm:
        if not 1 <= hour <= 12:
            raise SpecError("%r: hour must be 1-12 with am/pm" % raw)
        # 12am is midnight and 12pm is noon -- the one everybody gets backwards.
        if ampm.lower() == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    elif not 0 <= hour <= 23:
        raise SpecError("%r: hour must be 0-23" % raw)

    if not 0 <= minute <= 59:
        raise SpecError("%r: minute must be 0-59" % raw)
    if not 0 <= second <= 59:
        raise SpecError("%r: second must be 0-59" % raw)
    return hour, minute, second


def parse(text, repeat=None):
    # type: (str, str) -> Spec
    """Parse a user time spec. Raises SpecError on anything malformed."""
    if text is None:
        raise SpecError("no time given")
    raw = text
    text = text.strip()
    if not text:
        raise SpecError("no time given")

    days = parse_repeat(repeat) if repeat else None

    # Relative delay: +90m, +1h30m, +45s
    if text.startswith("+"):
        if days:
            raise SpecError("a relative time like %r cannot repeat" % raw)
        match = _DELAY_RE.match(text.replace(" ", ""))
        if not match or not any(match.group(g) for g in ("d", "h", "m", "s")):
            raise SpecError(
                "cannot parse delay %r (try +90m, +2h, +1h30m)" % raw
            )
        delta = timedelta(
            days=int(match.group("d") or 0),
            hours=int(match.group("h") or 0),
            minutes=int(match.group("m") or 0),
            seconds=int(match.group("s") or 0),
        )
        if delta <= timedelta(0):
            raise SpecError("delay %r is zero -- nothing to wait for" % raw)
        return Spec(DELAY, raw, delta=delta)

    # Absolute: 2026-07-29 06:30
    match = _DATE_RE.match(text)
    if match:
        if days:
            raise SpecError("a dated alarm like %r cannot repeat" % raw)
        hour, minute, second = _parse_clock(match.group("rest"), raw)
        try:
            date = datetime.strptime(match.group("date"), "%Y-%m-%d")
        except ValueError:
            # Catches 2026-02-30 and friends.
            raise SpecError("%r is not a real date" % match.group("date"))
        return Spec(
            ABSOLUTE, raw,
            when=date.replace(hour=hour, minute=minute, second=second),
        )

    # 'tomorrow 07:00' is sugar for a time-of-day forced a day out.
    lowered = text.lower()
    if lowered.startswith("tomorrow"):
        if days:
            raise SpecError("%r cannot repeat" % raw)
        rest = text[len("tomorrow"):].strip()
        if not rest:
            raise SpecError("'tomorrow' needs a time, e.g. 'tomorrow 07:00'")
        hour, minute, second = _parse_clock(rest, raw)
        return Spec(TIME_OF_DAY, raw, hour=hour, minute=minute, second=second,
                    days=frozenset([-1]))

    hour, minute, second = _parse_clock(text, raw)
    return Spec(TIME_OF_DAY, raw, hour=hour, minute=minute, second=second,
                days=days)


def next_occurrence(spec, now):
    # type: (Spec, datetime) -> datetime
    """First firing time strictly after ``now``.

    Returns None for a one-shot absolute alarm whose time has already passed.
    """
    if spec.kind == DELAY:
        try:
            return now + spec.delta
        except OverflowError:
            raise SpecError("%r lands past the end of representable time" % spec.raw)

    if spec.kind == ABSOLUTE:
        return spec.when if spec.when > now else None

    days = spec.days
    if days == frozenset([-1]):  # 'tomorrow' sentinel: always the next day
        return (now + timedelta(days=1)).replace(
            hour=spec.hour, minute=spec.minute, second=spec.second,
            microsecond=0,
        )

    candidate = now.replace(
        hour=spec.hour, minute=spec.minute, second=spec.second, microsecond=0
    )
    # Strictly-after: an alarm set for exactly now means tomorrow, not
    # an instant ring.
    if candidate <= now:
        candidate += timedelta(days=1)

    if days:
        for _ in range(8):
            if candidate.weekday() in days:
                return candidate
            candidate += timedelta(days=1)
        raise SpecError("repeat spec %r matched no day" % spec.raw)
    return candidate


def next_after_fire(spec, fired_at):
    # type: (Spec, datetime) -> datetime
    """Reschedule a repeating alarm after it fired.

    Computed from the *scheduled* time, not from 'now', so snoozing a daily
    alarm does not walk it later every morning.
    """
    if not spec.days or spec.days == frozenset([-1]):
        return None
    return next_occurrence(spec, fired_at)
