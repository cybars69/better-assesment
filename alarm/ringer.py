"""Making noise, with a fallback chain that never takes the process down.

Order: platform audio player -> terminal BEL -> printed banner. A headless
box, a missing audio device and a piped stdout all degrade instead of
crashing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

_MAC_SOUNDS = [
    "/System/Library/Sounds/Sosumi.aiff",
    "/System/Library/Sounds/Ping.aiff",
    "/System/Library/Sounds/Glass.aiff",
]
_LINUX_SOUNDS = [
    "/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga",
    "/usr/share/sounds/freedesktop/stereo/complete.oga",
    "/usr/share/sounds/alsa/Front_Center.wav",
]


def _first_existing(paths):
    for path in paths:
        if os.path.isfile(path):
            return path
    return None


def detect_backend():
    """Pick an audio command, or None if we have to fall back to the bell."""
    if sys.platform == "darwin":
        player = shutil.which("afplay")
        sound = _first_existing(_MAC_SOUNDS)
        if player and sound:
            return ("afplay", [player, sound])
    elif sys.platform.startswith("linux"):
        sound = _first_existing(_LINUX_SOUNDS)
        for name in ("paplay", "aplay", "ffplay"):
            player = shutil.which(name)
            if not player or not sound:
                continue
            if name == "ffplay":
                return (name, [player, "-nodisp", "-autoexit", "-loglevel",
                               "quiet", sound])
            return (name, [player, sound])
        speaker = shutil.which("spd-say")
        if speaker:
            return ("spd-say", [speaker, "alarm"])
    elif sys.platform.startswith("win"):
        try:
            import winsound  # noqa: F401
            return ("winsound", None)
        except ImportError:
            pass
    return (None, None)


class Ringer(object):
    """One ring cycle. ``start`` is non-blocking so the caller stays
    responsive to a dismiss keypress; ``stop`` must always run."""

    def __init__(self, stream=None, force_bell=False):
        self.stream = stream if stream is not None else sys.stderr
        self.name, self._argv = (None, None) if force_bell else detect_backend()
        self._proc = None
        self._warned = False

    def describe(self):
        return self.name or "terminal bell"

    def start(self):
        if self.name == "winsound":
            self._beep_windows()
            return
        if self._argv:
            try:
                self._proc = subprocess.Popen(
                    self._argv,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except (OSError, ValueError) as exc:
                # Player vanished between detection and launch, or is not
                # executable. Drop to the bell for the rest of this run.
                if not self._warned:
                    self.stream.write("warning: %s failed (%s); using the "
                                      "terminal bell\n" % (self.name, exc))
                    self._warned = True
                self.name, self._argv = None, None
        self._bell()

    def _beep_windows(self):
        try:
            import winsound
            winsound.Beep(880, 400)
        except Exception:
            self._bell()

    def _bell(self):
        # BEL on stderr, so redirecting stdout to a file does not eat it.
        try:
            self.stream.write("\a")
            self.stream.flush()
        except (OSError, ValueError):
            pass  # closed stream; the printed banner is the last resort

    def poll_done(self):
        """True when the current sound has finished playing."""
        if self._proc is None:
            return True
        return self._proc.poll() is not None

    def stop(self):
        """Kill and reap. Without this, audio keeps playing after we exit."""
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
