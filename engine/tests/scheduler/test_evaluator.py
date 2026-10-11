from datetime import datetime, timezone, timedelta

import pytest

from dataroute.scheduler.evaluator import next_run_time
from dataroute.enums import ScheduleType


_FIRST = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _dt(offset_seconds: int = 0) -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)


def test_manual_returns_none():
    result = next_run_time(
        schedule_type=ScheduleType.MANUAL,
        schedule_config=None,
        last_run_queued_at=None,
        last_run_completed_at=None,
        last_run_duration_seconds=None,
        first_run_at=_FIRST,
    )
    assert result is None


def test_fixed_interval_no_previous_run():
    result = next_run_time(
        schedule_type=ScheduleType.FIXED_INTERVAL,
        schedule_config={"interval_seconds": 3600},
        last_run_queued_at=None,
        last_run_completed_at=None,
        last_run_duration_seconds=None,
        first_run_at=_FIRST,
    )
    assert result == _FIRST


def test_fixed_interval_after_completion():
    completed = _dt(-60)
    result = next_run_time(
        schedule_type=ScheduleType.FIXED_INTERVAL,
        schedule_config={"interval_seconds": 3600},
        last_run_queued_at=_dt(-3700),
        last_run_completed_at=completed,
        last_run_duration_seconds=60,
        first_run_at=_FIRST,
    )
    expected = completed + timedelta(seconds=3600)
    assert abs((result - expected).total_seconds()) < 1


def test_sla_driven_within_sla():
    queued = _dt(-60)
    result = next_run_time(
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60},
        last_run_queued_at=queued,
        last_run_completed_at=_dt(0),
        last_run_duration_seconds=60,
        first_run_at=_FIRST,
    )
    expected = queued + timedelta(seconds=3540)
    assert abs((result - expected).total_seconds()) < 1


def test_sla_driven_sla_breached_starts_immediately():
    queued = _dt(-7200)
    completed = _dt(-60)
    result = next_run_time(
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60},
        last_run_queued_at=queued,
        last_run_completed_at=completed,
        last_run_duration_seconds=7140,
        first_run_at=_FIRST,
    )
    assert result <= datetime.now(timezone.utc)


def test_sla_driven_accepts_naive_datetimes():
    # SQLite returns naive datetimes; the evaluator must not raise comparing them to now.
    naive_now = datetime.now(timezone.utc).replace(tzinfo=None)
    result = next_run_time(
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60},
        last_run_queued_at=naive_now - timedelta(seconds=60),
        last_run_completed_at=naive_now,
        last_run_duration_seconds=60,
        first_run_at=_FIRST,
    )
    assert result is not None
    assert result.tzinfo is not None


def test_sla_driven_min_interval_floor():
    queued = _dt(-10)
    result = next_run_time(
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 300},
        last_run_queued_at=queued,
        last_run_completed_at=_dt(-9),
        last_run_duration_seconds=1,
        first_run_at=_FIRST,
    )
    assert result > datetime.now(timezone.utc)


def test_sla_driven_first_run_is_the_anchor():
    result = next_run_time(
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": 3600},
        last_run_queued_at=None,
        last_run_completed_at=None,
        last_run_duration_seconds=None,
        first_run_at=_FIRST.replace(tzinfo=None),
    )
    assert result == _FIRST


def test_sla_breach_slot_does_not_depend_on_when_it_is_evaluated():
    # L-02: a breached SLA returned now, so no two evaluations agreed on a slot.
    queued = datetime(2026, 1, 1, tzinfo=timezone.utc)
    kwargs = dict(
        schedule_type=ScheduleType.SLA_DRIVEN,
        schedule_config={"sla_seconds": 3600, "min_interval_seconds": 60},
        last_run_queued_at=queued, last_run_completed_at=queued + timedelta(seconds=60),
        last_run_duration_seconds=60, first_run_at=_FIRST,
    )
    assert next_run_time(**kwargs) == next_run_time(**kwargs) == queued + timedelta(seconds=3540)


def test_fixed_interval_after_a_run_that_never_completed_anchors_on_its_queue_time():
    queued = datetime(2026, 2, 1, tzinfo=timezone.utc)
    result = next_run_time(
        schedule_type=ScheduleType.FIXED_INTERVAL,
        schedule_config={"interval_seconds": 600},
        last_run_queued_at=queued,
        last_run_completed_at=None,
        last_run_duration_seconds=None,
        first_run_at=_FIRST,
    )
    assert result == queued + timedelta(seconds=600)
