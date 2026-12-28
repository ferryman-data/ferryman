import ipaddress
import math
import threading
import time
import uuid
from collections import deque

# The most keys either limit keeps. Past it the oldest go: a flood of new keys must cost its
# sender memory no more than this, and the few guesses it frees elsewhere cost it thousands of
# requests each.
_MAX_KEYS = 10_000
# The most checks of an unsaved connection one caller may ask for in a minute (#288): a person
# correcting a form needs a handful, and each one connects somewhere the caller chose.
CONNECTION_CHECKS_PER_MINUTE = 20


def caller_network(host: str) -> str:
    # Whom a sign-in attempt counts against: an IPv4 address, or an IPv6 one's /64, the least one
    # customer is given, any of whose addresses its holder can send from.
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network((int(address), 64), strict=False))


class LoginThrottle:
    # Failed logins per (client network, email) in a sliding window. Keyed on both so an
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
        while entries and entries[0][0] <= now - self._window:
            entries.popleft()
        return entries

    def take(self, key: tuple, attempt: object = None) -> int | None:
        # Counts the attempt and returns None, or refuses it and returns the seconds to wait.
        # Counted before the password is checked, under the lock: checked first and counted
        # after, every guess sent at once passed the check before any of them was counted.
        # reset() takes a successful one back, and give_back() the one it is told, by the
        # `attempt` it was counted with.
        with self._lock:
            now = self._clock()
            entries = self._recent(key, now)
            if len(entries) >= self._max:
                return max(1, math.ceil(entries[0][0] + self._window - now))
            entries.append((now, attempt))
            self._failures.pop(key, None)
            self._failures[key] = entries
            if len(self._failures) > _MAX_KEYS:
                for k in [k for k in self._failures if not self._recent(k, now)]:
                    del self._failures[k]
                for k in list(self._failures)[: max(0, len(self._failures) - _MAX_KEYS)]:
                    del self._failures[k]
            return None

    def reset(self, key: tuple) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def give_back(self, key: tuple, attempt: object) -> None:
        # This attempt was never checked (the database didn't answer): it was no wrong password,
        # and an outage would otherwise lock out everyone who tried to sign in during it. Only
        # this one, which may be gone already: another counted meanwhile is someone's guess.
        with self._lock:
            entries = self._failures.get(key, deque())
            for entry in entries:
                if entry[1] is attempt:
                    entries.remove(entry)
                    return


class KeyRateLimit:
    # Requests per API key in a sliding minute. In-process like LoginThrottle: each API replica
    # keeps its own count, so N replicas allow up to N times the limit, and a restart clears it.
    def __init__(self, per_minute: int, window_seconds: float = 60, clock=time.monotonic):
        self._max = per_minute
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[object, deque] = {}
        self._lock = threading.Lock()

    def take(self, key: uuid.UUID) -> int | None:
        # Counts the request and returns None, or refuses it and returns the seconds to wait.
        if self._max <= 0:
            return None
        with self._lock:
            now = self._clock()
            hits = self._hits.get(key, deque())
            while hits and hits[0] <= now - self._window:
                hits.popleft()
            if len(hits) >= self._max:
                return max(1, math.ceil(hits[0] + self._window - now))
            hits.append(now)
            self._hits.pop(key, None)
            self._hits[key] = hits
            if len(self._hits) > _MAX_KEYS:
                for k in [k for k, h in self._hits.items() if not h or h[-1] <= now - self._window]:
                    del self._hits[k]
                for k in list(self._hits)[: max(0, len(self._hits) - _MAX_KEYS)]:
                    del self._hits[k]
            return None
