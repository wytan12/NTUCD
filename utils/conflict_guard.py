"""Tell a brief polling overlap apart from a real second bot instance.

Telegram allows one getUpdates connection per bot token. When Heroku restarts
the worker (daily cycling, every deploy, every config-var change) the new dyno
starts polling a few seconds before the old one has shut down, and one of them
gets `telegram.error.Conflict`. That is expected and heals itself in seconds.

A Conflict that keeps coming back for longer than that means something else is
genuinely polling with the production token (a second dyno, another Heroku app,
someone's laptop) — that one is worth an alert.

`ConflictGuard.record()` tracks the current run ("streak") of Conflicts and
returns True exactly once per streak, when it has lasted past `alert_after`.
"""

import time


class ConflictGuard:
    def __init__(self, alert_after=90.0, reset_after=60.0, clock=time.monotonic):
        # alert_after: seconds a streak must last before it is reported.
        # reset_after: a quiet gap this long ends the streak.
        self.alert_after = alert_after
        self.reset_after = reset_after
        self._clock = clock
        self._first = None
        self._last = None
        self._alerted = False

    def record(self):
        """Note one Conflict. Returns True when this streak should alert now."""
        now = self._clock()
        if self._last is None or now - self._last > self.reset_after:
            self._first = now
            self._alerted = False
        self._last = now
        if not self._alerted and now - self._first >= self.alert_after:
            self._alerted = True
            return True
        return False

    def streak_seconds(self):
        if self._first is None:
            return 0.0
        return self._last - self._first
