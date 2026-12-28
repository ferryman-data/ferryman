import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ferryman.enums import ACTIVE_RUN_STATUSES, CancelCause, PipelineStatus, RunStatus, ScheduleType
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
    schedule_since=None,
    backfill=None,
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
        schedule_since=schedule_since,
        backfill=backfill,
    )


def _run(
    status,
    attempt=1,
    queued_at=None,
    started_at=None,
    completed_at=None,
    checkpoint_data=None,
    scheduled_for=None,
    job_run_id=None,
    job_deleted=False,
    cancel_cause=None,
):
    return SimpleNamespace(
        job_deleted=job_deleted,
        cancel_cause=cancel_cause,
        job_run_id=job_run_id,
        scheduled_for=scheduled_for,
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
    failed = _FIRST + timedelta(minutes=5, seconds=7)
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
    last = _run(RunStatus.FAILED, completed_at=datetime(2026, 1, 1, 12, 0, 7))

    plan = upcoming_run(_pipeline(retry_delay_seconds=60), last)

    assert plan.at == datetime(2026, 1, 1, 12, 1, 7, tzinfo=timezone.utc)


_AT_TWO = {"times": ["02:00"], "time_zone": "UTC"}


def _timed(config=_AT_TWO, **kwargs):
    return _pipeline(schedule_type=ScheduleType.TIME_OF_DAY, config=config, **kwargs)


def test_a_timed_pipeline_that_has_never_run_waits_for_its_first_set_time():
    plan = upcoming_run(_timed(), None)

    assert plan == UpcomingRun(at=datetime(2026, 1, 1, 2, tzinfo=timezone.utc), attempt=1, kind="scheduled")


def test_a_timed_pipeline_runs_next_at_the_first_set_time_after_its_latest_run():
    slot = datetime(2026, 1, 5, 2, tzinfo=timezone.utc)
    last = _run(
        RunStatus.SUCCEEDED,
        queued_at=slot + timedelta(seconds=4),
        scheduled_for=slot,
        completed_at=slot + timedelta(minutes=3),
    )

    assert upcoming_run(_timed(), last).at == slot + timedelta(days=1)


def test_a_run_queued_by_hand_before_a_set_time_does_not_take_its_place():
    last = _run(RunStatus.SUCCEEDED, queued_at=datetime(2026, 1, 5, 1, 50, tzinfo=timezone.utc))

    assert upcoming_run(_timed(), last).at == datetime(2026, 1, 5, 2, tzinfo=timezone.utc)


def test_set_times_missed_since_the_latest_run_are_one_run_for_the_first_of_them():
    config = {"times": ["02:00", "08:00", "14:00"], "time_zone": "UTC"}
    last = _run(RunStatus.SUCCEEDED, queued_at=datetime(2026, 1, 5, 2, 0, 3, tzinfo=timezone.utc))

    missed = upcoming_run(_timed(config), last)
    caught_up = _run(
        RunStatus.SUCCEEDED, queued_at=datetime(2026, 1, 7, 9, tzinfo=timezone.utc), scheduled_for=missed.at
    )

    assert missed.at == datetime(2026, 1, 5, 8, tzinfo=timezone.utc)
    assert upcoming_run(_timed(config), caught_up).at == datetime(2026, 1, 7, 14, tzinfo=timezone.utc)


def test_a_slot_queued_before_its_time_by_the_database_clock_is_not_planned_again():
    slot = datetime(2026, 1, 5, 2, tzinfo=timezone.utc)
    last = _run(RunStatus.SUCCEEDED, queued_at=slot - timedelta(seconds=2), scheduled_for=slot)

    assert upcoming_run(_timed(), last).at == slot + timedelta(days=1)


def test_a_timed_schedule_runs_only_times_after_it_was_last_set():
    last = _run(RunStatus.SUCCEEDED, queued_at=datetime(2026, 1, 1, 2, 0, 1, tzinfo=timezone.utc))
    edited = _timed({"times": ["02:00", "14:00"], "time_zone": "UTC"}, schedule_since=datetime(2026, 1, 9, 15))

    assert upcoming_run(edited, last).at == datetime(2026, 1, 10, 2, tzinfo=timezone.utc)


def test_a_timed_pipeline_waits_while_a_run_is_active_and_retries_a_failure_first():
    active = _run(RunStatus.RUNNING, queued_at=datetime(2026, 1, 5, 2, tzinfo=timezone.utc))
    failed = _run(
        RunStatus.FAILED,
        queued_at=datetime(2026, 1, 5, 2, tzinfo=timezone.utc),
        completed_at=datetime(2026, 1, 5, 2, 1, tzinfo=timezone.utc),
    )

    assert upcoming_run(_timed(), active) is None
    assert upcoming_run(_timed(), failed).kind == "retry"


def test_a_capped_run_that_was_a_jobs_step_is_not_carried_on_by_the_schedule():
    # The step is that one run (#213); the job's next run reads on from its checkpoint.
    pipeline = _pipeline(ScheduleType.MANUAL)
    capped = dict(completed_at=_FIRST, checkpoint_data={"resume": {"cursor": 1}})
    assert upcoming_run(pipeline, _run(RunStatus.SUCCEEDED, **capped)).kind == "continue"
    assert upcoming_run(pipeline, _run(RunStatus.SUCCEEDED, job_run_id=uuid.uuid4(), **capped)) is None


@pytest.mark.parametrize("of_a_job", [{"job_run_id": uuid.uuid4()}, {"job_deleted": True}])
def test_a_pipeline_taken_out_of_its_job_goes_on_by_its_own_schedule(of_a_job):
    # Its last run, a failed step with retries left, was planned a retry that only the job run may
    # queue, and nothing else was ever planned after it.
    failed = _run(RunStatus.FAILED, completed_at=_FIRST + timedelta(minutes=1), **of_a_job)

    plan = upcoming_run(_pipeline(config={"interval_seconds": 600}), failed)

    assert plan == UpcomingRun(at=_FIRST + timedelta(minutes=11), attempt=1, kind="scheduled")
    assert upcoming_run(_pipeline(ScheduleType.MANUAL), failed) is None


def test_a_step_of_a_job_since_deleted_is_not_carried_on():
    capped = _run(RunStatus.SUCCEEDED, completed_at=_FIRST, checkpoint_data={"resume": {"cursor": 1}}, job_deleted=True)
    assert upcoming_run(_pipeline(ScheduleType.MANUAL), capped) is None


def test_a_retry_canceled_while_it_waited_skips_no_set_time():
    # Its slot, hours ahead, was taken for one that ran: every set time before it was skipped.
    failed_at = datetime(2026, 1, 5, 2, 5, tzinfo=timezone.utc)
    canceled = dict(attempt=5, queued_at=failed_at, scheduled_for=failed_at + timedelta(hours=16))
    timed = _timed({"times": ["02:00", "06:00", "10:00"], "time_zone": "UTC"})
    at_seven = _run(RunStatus.CANCELED, completed_at=datetime(2026, 1, 5, 7, tzinfo=timezone.utc), **canceled)
    ran = _run(RunStatus.SUCCEEDED, completed_at=failed_at + timedelta(hours=17), **canceled)

    assert upcoming_run(timed, at_seven).at == datetime(2026, 1, 5, 10, tzinfo=timezone.utc)
    assert upcoming_run(timed, ran).at == datetime(2026, 1, 6, 2, tzinfo=timezone.utc)


def test_a_retry_never_takes_the_slot_of_a_set_time():
    # Canceled while it waited, it keeps (pipeline, slot): the set time was refused on every tick
    # from then on, whatever ran in between.
    six = datetime(2026, 1, 5, 18, tzinfo=timezone.utc)
    timed = _timed({"times": ["10:00", "18:00"], "time_zone": "UTC"})
    failed = _run(RunStatus.FAILED, completed_at=six - timedelta(seconds=timed.retry_delay_seconds))

    retry = upcoming_run(timed, failed)

    assert (retry.kind, retry.at) == ("retry", six + timedelta(microseconds=1))
    at_ten = six - timedelta(hours=8)
    ran = _run(RunStatus.SUCCEEDED, queued_at=at_ten, completed_at=at_ten, scheduled_for=at_ten)
    assert upcoming_run(timed, ran).at == six


def test_a_first_attempt_canceled_just_before_its_slot_is_not_planned_again():
    # Queued by a scheduler whose clock is ahead of the database's.
    slot = datetime(2026, 1, 5, 2, tzinfo=timezone.utc)
    early = slot - timedelta(seconds=2)
    canceled = _run(RunStatus.CANCELED, queued_at=early, completed_at=early, scheduled_for=slot)

    assert upcoming_run(_timed(), canceled).at == slot + timedelta(days=1)


@pytest.mark.parametrize("cause", ["PAUSE", "EDIT", "DISABLE"])
@pytest.mark.parametrize("schedule", [ScheduleType.MANUAL, ScheduleType.FIXED_INTERVAL])
def test_a_part_canceled_before_it_ran_is_queued_again_until_the_pass_is_finished(schedule, cause):
    # Pausing a manual pipeline cancels the queued next part, and nothing queued one after a resume.
    canceled = _run(RunStatus.CANCELED, attempt=2, completed_at=_FIRST, cancel_cause=CancelCause(cause))
    begun = {"rows": 4, "since": _FIRST.isoformat()}

    assert upcoming_run(_pipeline(schedule, backfill=begun), canceled) == UpcomingRun(
        at=_FIRST, attempt=2, kind="continue"
    )
    for ends_it in (
        _run(RunStatus.CANCELED, completed_at=_FIRST),  # a person's cancel
        _run(RunStatus.CANCELED, completed_at=_FIRST, cancel_cause=CancelCause.RUN_NOW),
    ):
        plan = upcoming_run(_pipeline(schedule, backfill=begun), ends_it)
        assert plan is None if schedule == ScheduleType.MANUAL else plan.kind == "scheduled"
    # No pass under way: a manual run asked for once isn't asked for again.
    assert upcoming_run(_pipeline(ScheduleType.MANUAL), canceled) is None
    restarting = _pipeline(ScheduleType.MANUAL, backfill=begun)
    restarting.restart_id = uuid.uuid4()
    assert upcoming_run(restarting, canceled) is None
