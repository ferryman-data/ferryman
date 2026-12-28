import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from ferryman.api import throttle
from ferryman.api.throttle import KeyRateLimit, LoginThrottle, caller_network


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_blocks_after_the_failure_budget_and_reports_retry_after():
    clock = _Clock()
    t = LoginThrottle(max_failures=3, window_seconds=60, clock=clock)
    key = ("10.0.0.1", "a@x.com")
    for _ in range(3):
        assert t.take(key) is None
    assert t.take(key) == 60
    clock.now += 45
    assert t.take(key) == 15


def test_failures_age_out_of_the_window():
    clock = _Clock()
    t = LoginThrottle(max_failures=2, window_seconds=60, clock=clock)
    key = ("10.0.0.1", "a@x.com")
    assert (t.take(key), t.take(key)) == (None, None)
    clock.now += 61
    assert t.take(key) is None


def test_keys_are_independent_so_a_victim_cannot_be_locked_out_from_elsewhere():
    t = LoginThrottle(max_failures=1, window_seconds=60, clock=_Clock())
    assert t.take(("10.0.0.1", "a@x.com")) is None
    assert t.take(("10.0.0.1", "a@x.com")) is not None
    assert t.take(("10.0.0.2", "a@x.com")) is None
    assert t.take(("10.0.0.1", "b@x.com")) is None


def test_reset_clears_the_key():
    t = LoginThrottle(max_failures=1, window_seconds=60, clock=_Clock())
    key = ("10.0.0.1", "a@x.com")
    assert t.take(key) is None
    t.reset(key)
    assert t.take(key) is None


def test_attempts_made_at_once_are_counted_before_any_is_checked():
    # The limit was read, the password checked, then the failure counted: forty guesses sent
    # together all read "no failures yet" (#268).
    t = LoginThrottle(max_failures=5, window_seconds=60, clock=_Clock())
    key = ("10.0.0.1", "a@x.com")
    go = threading.Barrier(40)

    def guess():
        go.wait()
        return t.take(key)

    with ThreadPoolExecutor(max_workers=40) as pool:
        answers = list(pool.map(lambda _: guess(), range(40)))
    assert sum(a is None for a in answers) == 5


def test_a_flood_of_new_keys_keeps_no_more_than_the_cap(monkeypatch):
    monkeypatch.setattr(throttle, "_MAX_KEYS", 100)
    t = LoginThrottle(max_failures=1, window_seconds=60, clock=_Clock())
    for i in range(500):
        t.take(("10.0.0.1", f"{i}@x.com"))
    assert len(t._failures) == 100
    # The newest are the ones kept.
    assert t.take(("10.0.0.1", "499@x.com")) is not None


def test_pruning_expired_keys_below_the_cap_removes_no_live_one(monkeypatch):
    # The overflow went negative once the expired keys were gone, and a negative slice end
    # deleted live counters (review of #338).
    monkeypatch.setattr(throttle, "_MAX_KEYS", 100)
    clock = _Clock()
    t = LoginThrottle(max_failures=1, window_seconds=60, clock=clock)
    for i in range(60):
        t.take(("10.0.0.1", f"old{i}@x.com"))
    clock.now += 61
    for i in range(41):
        t.take(("10.0.0.1", f"new{i}@x.com"))
    assert len(t._failures) == 41
    assert all(t.take(("10.0.0.1", f"new{i}@x.com")) is not None for i in range(41))


def test_the_key_rate_limit_keeps_no_more_than_the_cap_of_live_keys(monkeypatch):
    monkeypatch.setattr(throttle, "_MAX_KEYS", 100)
    limit = KeyRateLimit(per_minute=1, clock=_Clock())
    for i in range(500):
        limit.take(i)
    assert len(limit._hits) == 100
    assert limit.take(499) is not None


def test_a_key_gets_its_requests_a_minute_then_waits_for_the_oldest_to_age_out():
    clock = _Clock()
    limit = KeyRateLimit(per_minute=3, clock=clock)
    assert [limit.take("k") for _ in range(3)] == [None, None, None]
    clock.now += 20
    assert limit.take("k") == 40
    clock.now += 40
    assert limit.take("k") is None


def test_a_refused_request_does_not_use_up_the_window():
    clock = _Clock()
    limit = KeyRateLimit(per_minute=1, clock=clock)
    assert limit.take("k") is None
    for _ in range(5):
        assert limit.take("k") == 60
    clock.now += 60
    assert limit.take("k") is None


def test_keys_are_counted_apart_and_zero_means_no_limit():
    clock = _Clock()
    limit = KeyRateLimit(per_minute=1, clock=clock)
    assert limit.take("a") is None and limit.take("b") is None
    assert limit.take("a") == 60
    unlimited = KeyRateLimit(per_minute=0, clock=clock)
    assert all(unlimited.take("a") is None for _ in range(1000))


@pytest.mark.parametrize(
    "host, counted",
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
        ("", ""),
    ],
)
def test_an_ipv6_caller_is_counted_by_network(host, counted):
    assert caller_network(host) == counted


def test_giving_back_takes_only_the_attempt_it_is_told():
    clock = _Clock()
    t = LoginThrottle(max_failures=2, window_seconds=60, clock=clock)
    key, slow, guess = ("10.0.0.1", "a@example.com"), object(), object()
    t.take(key, slow)
    t.reset(key)
    # Counted after the reset: the slow one's failure is not this guess's.
    t.take(key, guess)
    t.give_back(key, slow)
    t.take(key)
    assert t.take(key) is not None
    t.give_back(key, guess)
    assert t.take(key) is None
