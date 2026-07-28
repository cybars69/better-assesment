"""Terminal input and output.

The single most important thing in this module is that the terminal is
restored no matter how we leave. A process that exits with the tty still in
cbreak mode leaves the user's shell broken.
"""

from __future__ import annotations

import contextlib
import select
import sys

try:
    import termios
    import tty
except ImportError:  # pragma: no cover - Windows
    termios = None
    tty = None


def stdin_is_tty():
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except (ValueError, AttributeError):
        return False


def stdout_is_tty():
    try:
        return bool(sys.stdout) and sys.stdout.isatty()
    except (ValueError, AttributeError):
        return False


@contextlib.contextmanager
def raw_mode():
    """cbreak on stdin, guaranteed restored.

    A no-op when stdin is not a tty (cron, pipes, nohup) or on a platform
    without termios.
    """
    if termios is None or not stdin_is_tty():
        yield False
        return
    fd = sys.stdin.fileno()
    try:
        saved = termios.tcgetattr(fd)
    except termios.error:
        yield False
        return
    try:
        tty.setcbreak(fd)
        yield True
    finally:
        # TCSADRAIN, not TCSANOW: let queued output flush before restoring.
        with contextlib.suppress(termios.error, ValueError, OSError):
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def read_key(timeout):
    """One keypress within ``timeout`` seconds, or None. Requires raw_mode."""
    if not stdin_is_tty():
        return None
    try:
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
    except (OSError, ValueError):
        return None
    if not ready:
        return None
    try:
        return sys.stdin.read(1)
    except (OSError, ValueError):
        return None


def drain_input():
    """Discard buffered keystrokes so a key mashed during the countdown does
    not instantly dismiss the alarm that follows."""
    if not stdin_is_tty():
        return
    while read_key(0) is not None:
        pass


def format_duration(seconds):
    seconds = int(max(0, seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%dh %02dm %02ds" % (hours, minutes, secs)
    if minutes:
        return "%dm %02ds" % (minutes, secs)
    return "%ds" % secs


class Display(object):
    def __init__(self, stream=None, use_tty=None):
        self.stream = stream if stream is not None else sys.stdout
        self.tty = stdout_is_tty() if use_tty is None else use_tty
        self._dirty = False

    def line(self, text):
        self.clear()
        self.stream.write(text + "\n")
        self.stream.flush()

    def status(self, text):
        """In-place countdown; only on a tty, otherwise it would spew
        thousands of lines into a log file."""
        if not self.tty:
            return
        self.stream.write("\r\033[K" + text)
        self.stream.flush()
        self._dirty = True

    def clear(self):
        if self._dirty and self.tty:
            self.stream.write("\r\033[K")
            self.stream.flush()
            self._dirty = False
