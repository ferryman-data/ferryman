from datetime import datetime, timedelta, timezone

from ferryman.utc import aware, in_utc, iso

_PLUS_TWO = timezone(timedelta(hours=2))


def test_a_time_without_a_zone_is_utc():
    assert aware(datetime(2026, 12, 2, 9, 30)) == datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)
    assert in_utc(datetime(2026, 12, 2, 9, 30)) == datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)


def test_aware_keeps_a_times_own_zone_and_in_utc_rewrites_it():
    moment = datetime(2026, 12, 2, 11, 30, tzinfo=_PLUS_TWO)
    assert aware(moment).utcoffset() == timedelta(hours=2)
    assert in_utc(moment).utcoffset() == timedelta(0)
    assert in_utc(moment) == moment


def test_none_stays_none():
    assert aware(None) is None
    assert in_utc(None) is None
    assert iso(None) is None


def test_iso_writes_the_moment_with_its_offset():
    assert iso(datetime(2026, 12, 2, 9, 30, tzinfo=timezone.utc)) == "2026-12-02T09:30:00+00:00"
