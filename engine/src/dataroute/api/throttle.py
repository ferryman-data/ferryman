import math
import threading
import time
from collections import deque


class LoginThrottle:
    # Failed logins per (client address, email) in a sliding window. Keyed on both so an
    # attacker can't lock a victim out from another address. In-process: each API replica
    # keeps its own budget and a restart clears it.
    def __init__(self, max_failures: int = 5, window_seconds: float = 900, clock=time.monotonic):
        self._max = max_failures
        self._window = window_seconds
        self._clock = clock
        self._failures: dict[tuple, deque] = {}
        self._lock = threading.Lock()

    def _recent(self, key: tuple, now: float) -> deque:
        entries = self._failures.get(key, deque())
        while entries and entries[0] <= now - self._window:
            entries.popleft()
        return entries

    def retry_after(self, key: tuple) -> int | None:
        with self._lock:
            now = self._clock()
            entries = self._recent(key, now)
            if len(entries) < self._max:
                return None
            return max(1, math.ceil(entries[0] + self._window - now))

    def record_failure(self, key: tuple) -> None:
        with self._lock:
            now = self._clock()
            entries = self._recent(key, now)
            entries.append(now)
            self._failures[key] = entries
            if len(self._failures) > 10_000:
                for k in [k for k in self._failures if not self._recent(k, now)]:
                    del self._failures[k]

    def reset(self, key: tuple) -> None:
        with self._lock:
            self._failures.pop(key, None)


class KeyRateLimit:
    # Requests per API key in a sliding minute. In-process like LoginThrottle: each API replica
    # keeps its own count, so N replicas allow up to N times the limit, and a restart clears it.
    def __init__(self, per_minute: int, window_seconds: float = 60, clock=time.monotonic):
        self._max = per_minute
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[object, deque] = {}
        self._lock = threading.Lock()

    def take(self, key) -> int | None:
        # Counts the request and returns None, or refuses it and returns the seconds to wait.
        if self._max <= 0:
            return None
        with self._lock:
            now = self._clock()
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - self._window:
                hits.popleft()
            if len(hits) >= self._max:
                return max(1, math.ceil(hits[0] + self._window - now))
            hits.append(now)
            if len(self._hits) > 10_000:
                for k in [k for k, h in self._hits.items() if not h or h[-1] <= now - self._window]:
                    del self._hits[k]
            return None
