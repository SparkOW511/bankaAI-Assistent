"""Protection for the public demo: a password gate and message limits.

Both are off unless configured (UI_PASSWORD, UI_MAX_MESSAGES_PER_SESSION,
UI_MAX_MESSAGES_PER_HOUR). They protect the demo's LLM budget and keep strangers out;
they are not customer authentication. A real bank would put the app behind its identity
provider (e.g. Entra ID / Easy Auth) instead.
"""

import hmac
import threading
import time
from collections import deque

LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 300
LOGIN_FAILURE_DELAY_SECONDS = 1.0


def password_matches(supplied: str, expected: str) -> bool:
    """Constant-time comparison; an empty configured password never matches."""
    if not expected:
        return False
    return hmac.compare_digest(supplied.encode(), expected.encode())


class SlidingWindowLimiter:
    """At most `limit` events per `window` seconds, shared by all sessions of a process."""

    def __init__(self, limit: int, window: float = 3600.0, clock=time.monotonic) -> None:
        self.limit = limit
        self.window = window
        self._clock = clock
        self._events: deque[float] = deque()
        self._lock = threading.Lock()

    def try_acquire(self) -> bool:
        with self._lock:
            now = self._clock()
            while self._events and now - self._events[0] >= self.window:
                self._events.popleft()
            if len(self._events) >= self.limit:
                return False
            self._events.append(now)
            return True
