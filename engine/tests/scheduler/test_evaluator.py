from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ferryman.enums import ACTIVE_RUN_STATUSES, PipelineStatus, RunStatus, ScheduleType
from ferryman.scheduler.evaluator import UpcomingRun, next_run_time, upcoming_run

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
        last_run_queued_at=queued,
        last_run_completed_at=queued + timedelta(seconds=60),
        last_run_duration_seconds=60,
        first_run_at=_FIRST,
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


def _pipeline(
    schedule_type=ScheduleType.FIXED_INTERVAL,
    config=None,
    status=PipelineStatus.ACTIVE,
    max_retries=2,
    retry_delay_seconds=60,
):
    return SimpleNamespace(
        schedule_type=schedule_type,
        schedule_config=config,
        status=status,
        max_retries=max_retries,
        retry_delay_seconds=retry_delay_seconds,
        created_at=_FIRST,
        restart_id=None,
        moved_at=None,
    )


def _run(status, attempt=1, queued_at=None, started_at=None, completed_at=None, checkpoint_data=None):
    return SimpleNamespace(
        status=status,
        attempt=attempt,
        queued_at=queued_at or _FIRST,
        started_at=started_at,
        completed_at=completed_at,
        checkpoint_data=checkpoint_data,
    )


def test_a_pipeline_that_has_never_run_is_due_at_its_creation():
    plan = upcoming_run(_pipeline(config={"interval_seconds": 600}), None)

    assert plan == UpcomingRun(at=_FIRST, attempt=1, kind="scheduled")


def test_a_finished_run_schedules_the_next_one_an_interval_after_it_completed():
    done = _FIRST + timedelta(hours=1)
    last = _run(RunStatus.SUCCEEDED, completed_at=done)

    plan = upcoming_run(_pipeline(config={"interval_seconds": 600}), last)

    assert plan == UpcomingRun(at=done + timedelta(seconds=600), attempt=1, kind="scheduled")


def test_sla_uses_the_last_runs_duration():
    start = _FIRST + timedelta(hours=1)
    last = _run(RunStatus.SUCCEEDED, queued_at=start, started_at=start, completed_at=start + timedelta(seconds=100))

    plan = upcoming_run(_pipeline(ScheduleType.SLA_DRIVEN, {"sla_seconds": 1000, "min_interval_seconds": 60}), last)

    assert plan.at == start + timedelta(seconds=900)


@pytest.mark.parametrize("status", [PipelineStatus.PAUSED, PipelineStatus.DISABLED])
def test_only_an_active_pipeline_has_an_upcoming_run(status):
    assert upcoming_run(_pipeline(status=status), None) is None


def test_a_manual_pipeline_has_none():
    assert upcoming_run(_pipeline(ScheduleType.MANUAL), _run(RunStatus.SUCCEEDED)) is None


def test_nothing_is_planned_while_a_run_is_in_flight():
    for status in ACTIVE_RUN_STATUSES:
        assert upcoming_run(_pipeline(), _run(status)) is None


def test_a_failure_with_retries_left_plans_a_retry_with_backoff_from_the_failure():
    failed = _FIRST + timedelta(minutes=5)
    last = _run(RunStatus.FAILED, attempt=2, completed_at=failed)

    plan = upcoming_run(_pipeline(retry_delay_seconds=60, max_retries=3), last)

    assert plan == UpcomingRun(at=failed + timedelta(seconds=120), attempt=3, kind="retry")


def test_a_failed_run_without_completed_at_backs_off_from_its_queue_time():
    queued = _FIRST + timedelta(minutes=5)
    last = _run(RunStatus.FAILED, attempt=1, queued_at=queued)

    plan = upcoming_run(_pipeline(retry_delay_seconds=30), last)

    assert plan.at == queued + timedelta(seconds=30)


def test_a_manual_pipelines_failed_run_is_still_retried():
    last = _run(RunStatus.FAILED, completed_at=_FIRST)

    plan = upcoming_run(_pipeline(ScheduleType.MANUAL), last)

    assert plan.kind == "retry"


def test_once_retries_run_out_the_normal_schedule_resumes_at_attempt_one():
    done = _FIRST + timedelta(hours=1)
    last = _run(RunStatus.FAILED, attempt=3, completed_at=done)

    plan = upcoming_run(_pipeline(config={"interval_seconds": 600}, max_retries=2), last)

    assert plan == UpcomingRun(at=done + timedelta(seconds=600), attempt=1, kind="scheduled")


def test_naive_datetimes_from_sqlite_are_read_as_utc():
    last = _run(RunStatus.FAILED, completed_at=datetime(2026, 1, 1, 12, 0))

    plan = upcoming_run(_pipeline(retry_delay_seconds=60), last)

    assert plan.at == datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)
