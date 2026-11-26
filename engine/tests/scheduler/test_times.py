from datetime import datetime, timezone

import pytest

from ferryman.scheduler.times import next_time, same_schedule


def _utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


def _config(times, time_zone="UTC", days=None):
    config = {"times": times, "time_zone": time_zone}
    if days is not None:
        config["days"] = days
    return config


def test_the_next_time_is_strictly_after_the_instant_given():
    config = _config(["02:00", "14:30"])

    assert next_time(config, _utc(2026, 3, 3, 1, 59)) == _utc(2026, 3, 3, 2)
    assert next_time(config, _utc(2026, 3, 3, 2)) == _utc(2026, 3, 3, 14, 30)
    assert next_time(config, _utc(2026, 3, 3, 14, 30)) == _utc(2026, 3, 4, 2)


def test_the_order_times_are_listed_in_does_not_matter():
    assert next_time(_config(["14:30", "02:00"]), _utc(2026, 3, 3, 1)) == _utc(2026, 3, 3, 2)


def test_times_are_read_in_the_schedule_time_zone():
    config = _config(["07:00"], "America/Chicago")

    assert next_time(config, _utc(2026, 1, 15, 12)) == _utc(2026, 1, 15, 13)
    assert next_time(config, _utc(2026, 7, 15, 11)) == _utc(2026, 7, 15, 12)


def test_only_the_chosen_days_of_the_week_run_by_the_zone_calendar():
    weekdays = _config(["07:00"], "America/Chicago", ["mon", "tue", "wed", "thu", "fri"])
    # Friday 2026-01-16 07:00 in Chicago has passed: the next is Monday the 19th.
    assert next_time(weekdays, _utc(2026, 1, 16, 13)) == _utc(2026, 1, 19, 13)

    sunday = _config(["23:00"], "America/Chicago", ["sun"])
    # Sunday 23:00 in Chicago is Monday 05:00 UTC.
    assert next_time(sunday, _utc(2026, 1, 15)) == _utc(2026, 1, 19, 5)


def test_a_time_the_clocks_skip_runs_once_later_by_what_they_moved():
    # 2026-03-08 in New York: 02:00 to 03:00 doesn't happen.
    config = _config(["02:30"], "America/New_York")

    day_before = next_time(config, _utc(2026, 3, 7))
    skipped = next_time(config, day_before)

    assert day_before == _utc(2026, 3, 7, 7, 30)
    assert skipped == _utc(2026, 3, 8, 7, 30)
    assert next_time(config, skipped) == _utc(2026, 3, 9, 6, 30)


def test_a_skipped_time_and_the_time_it_lands_on_are_one_run():
    config = _config(["02:30", "03:30"], "America/New_York")

    first = next_time(config, _utc(2026, 3, 8, 5))

    assert first == _utc(2026, 3, 8, 7, 30)
    assert next_time(config, first) == _utc(2026, 3, 9, 6, 30)


def test_a_time_that_happens_twice_runs_on_the_first():
    # 2026-11-01 in New York: 01:00 to 02:00 happens twice.
    config = _config(["01:30"], "America/New_York")

    first = next_time(config, _utc(2026, 11, 1, 4))

    assert first == _utc(2026, 11, 1, 5, 30)
    assert next_time(config, first) == _utc(2026, 11, 2, 6, 30)


def test_a_time_skipped_at_midnight_is_found_from_the_day_after():
    # 2026-04-24 in Cairo: the clocks go from 00:00 to 01:00, so 00:30 lands on 01:30.
    config = _config(["00:30"], "Africa/Cairo")
    landed = _utc(2026, 4, 23, 22, 30)

    assert next_time(config, _utc(2026, 4, 23, 22, 10)) == landed
    assert next_time(config, landed) == _utc(2026, 4, 24, 21, 30)


def test_a_schedule_with_no_times_raises():
    with pytest.raises(ValueError):
        next_time(_config([]), _utc(2026, 1, 1))


def test_a_skipped_time_landing_on_the_next_date_does_not_hide_that_dates_earlier_time():
    # 2026-03-28 in Nuuk: 23:00 to midnight doesn't happen, so 23:30 lands on 00:30 the next
    # day, after that day's own 00:15.
    config = _config(["00:15", "23:30"], "America/Nuuk")

    first = next_time(config, _utc(2026, 3, 29, 0, 5))

    assert first == _utc(2026, 3, 29, 1, 15)
    assert next_time(config, first) == _utc(2026, 3, 29, 1, 30)


def test_the_same_times_in_another_order_or_with_every_day_listed_are_the_same_schedule():
    stored = {
        "times": ["14:00", "02:00"],
        "time_zone": "UTC",
        "days": ["sun", "mon", "tue", "wed", "thu", "fri", "sat"],
    }

    assert same_schedule(stored, {"times": ["02:00", "14:00"], "time_zone": "UTC"})
    assert not same_schedule(stored, {"times": ["02:00"], "time_zone": "UTC"})
    assert not same_schedule(stored, {"times": ["02:00", "14:00"], "time_zone": "Asia/Tokyo"})
    assert not same_schedule(stored, {"times": ["02:00", "14:00"], "time_zone": "UTC", "days": ["mon"]})
    assert not same_schedule(None, stored)
