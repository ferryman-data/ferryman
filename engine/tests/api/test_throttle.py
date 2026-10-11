from dataroute.api.throttle import LoginThrottle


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
        assert t.retry_after(key) is None
        t.record_failure(key)
    assert t.retry_after(key) == 60
    clock.now += 45
    assert t.retry_after(key) == 15


def test_failures_age_out_of_the_window():
    clock = _Clock()
    t = LoginThrottle(max_failures=2, window_seconds=60, clock=clock)
    key = ("10.0.0.1", "a@x.com")
    t.record_failure(key)
    t.record_failure(key)
    clock.now += 61
    assert t.retry_after(key) is None


def test_keys_are_independent_so_a_victim_cannot_be_locked_out_from_elsewhere():
    t = LoginThrottle(max_failures=1, window_seconds=60, clock=_Clock())
    t.record_failure(("10.0.0.1", "a@x.com"))
    assert t.retry_after(("10.0.0.1", "a@x.com")) is not None
    assert t.retry_after(("10.0.0.2", "a@x.com")) is None
    assert t.retry_after(("10.0.0.1", "b@x.com")) is None


def test_reset_clears_the_key():
    t = LoginThrottle(max_failures=1, window_seconds=60, clock=_Clock())
    key = ("10.0.0.1", "a@x.com")
    t.record_failure(key)
    t.reset(key)
    assert t.retry_after(key) is None
