from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import overload

from ferryman.enums import ACTIVE_RUN_STATUSES, PipelineStatus, RunStatus, ScheduleType
from ferryman.scheduler.times import next_time


def sla_seconds(schedule_config: dict | None) -> int:
    # How stale an SLA_DRIVEN pipeline's data may get; the SLA alert reads the same default.
    return (schedule_config or {}).get("sla_seconds", 3600)


@overload
def _as_utc(value: datetime) -> datetime: ...
@overload
def _as_utc(value: None) -> None: ...
def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def next_run_time(
    schedule_type: ScheduleType,
    schedule_config: dict | None,
    last_run_queued_at: datetime | None,
    last_run_completed_at: datetime | None,
    last_run_duration_seconds: int | None,
    *,
    first_run_at: datetime,
    last_run_scheduled_for: datetime | None = None,
    schedule_since: datetime | None = None,
) -> datetime | None:
    # The slot must be computed from state every scheduler instance sees alike, never from
    # "now": it is the scheduled_for that the dedup index (pipeline_id, scheduled_for)
    # compares, so a slot of now never matched and two schedulers queued two runs.
    first_run_at = _as_utc(first_run_at)
    last_run_queued_at = _as_utc(last_run_queued_at)
    last_run_completed_at = _as_utc(last_run_completed_at)

    if schedule_type == ScheduleType.MANUAL:
        return None

    if schedule_type == ScheduleType.FIXED_INTERVAL:
        interval = (schedule_config or {}).get("interval_seconds", 3600)
        if last_run_queued_at is None:
            return first_run_at
        # A run that ended without completed_at (canceled while queued) anchors on its
        # queue time; first_run_at would repeat the first run's slot, which the dedup index
        # then refuses on every tick.
        return (last_run_completed_at or last_run_queued_at) + timedelta(seconds=interval)

    if schedule_type == ScheduleType.SLA_DRIVEN:
        sla = sla_seconds(schedule_config)
        min_interval = (schedule_config or {}).get("min_interval_seconds", 60)

        if last_run_queued_at is None:
            return first_run_at

        duration = last_run_duration_seconds or 0
        ideal_next = last_run_queued_at + timedelta(seconds=sla - duration)
        min_next = last_run_queued_at + timedelta(seconds=min_interval)

        return max(ideal_next, min_next)

    if schedule_type == ScheduleType.TIME_OF_DAY:
        # The first set time after the latest of: when the pipeline was made, when its schedule
        # was last set (a time added at 15:00 for 14:00 is tomorrow's, never a run at once), and
        # the latest run. Of that run, the later of when it was queued and the slot it took: a
        # scheduler whose clock runs ahead of the database's queues a slot just before it by
        # queued_at, and the slot after queued_at alone would be that slot again, refused by the
        # dedup index on every tick. A time missed (the scheduler down, the pipeline paused, a
        # run still going) is therefore due at once, and several missed are one run.
        anchors = [first_run_at, _as_utc(schedule_since), last_run_queued_at, _as_utc(last_run_scheduled_for)]
        return next_time(schedule_config or {}, max(at for at in anchors if at is not None))

    return None


@dataclass(frozen=True)
class UpcomingRun:
    at: datetime
    attempt: int
    kind: str


def retries_left(pipeline, last_run) -> bool:
    return last_run is not None and last_run.status == RunStatus.FAILED and last_run.attempt <= pipeline.max_retries


def retry_after(pipeline, last_run) -> UpcomingRun | None:
    # The retry a failed run with retries left is owed, whatever the pipeline's status: its
    # backoff is counted from the failure, never from now.
    if not retries_left(pipeline, last_run):
        return None
    failed_at = _as_utc(last_run.completed_at or last_run.queued_at)
    delay = pipeline.retry_delay_seconds * (2 ** (last_run.attempt - 1))
    return UpcomingRun(at=failed_at + timedelta(seconds=delay), attempt=last_run.attempt + 1, kind="retry")


def left_more(last_run) -> bool:
    # Whether a successful run stopped at its cap: it keeps where it stopped in its checkpoint.
    return last_run.status == RunStatus.SUCCEEDED and (last_run.checkpoint_data or {}).get("resume") is not None


def stopped_at_cap(pipeline, last_run) -> bool:
    # Whether a capped run that stopped at its cap is followed at once by one that carries on
    # from there. Not with a restart pending: that run reads from elsewhere, and was asked for at
    # once or on the schedule. Nor from a run before the pipeline last moved: the next run won't
    # read its checkpoint (checkpoints.since_move).
    moved_at = _as_utc(pipeline.moved_at)
    return (
        pipeline.restart_id is None
        and left_more(last_run)
        and (moved_at is None or _as_utc(last_run.queued_at) >= moved_at)
    )


def upcoming_run(pipeline, last_run) -> UpcomingRun | None:
    # The one rule for what the scheduler queues next, read by both of its passes and by the
    # API's "next run": a second copy would drift, and a wrong prediction is worse than none.
    if pipeline.status != PipelineStatus.ACTIVE:
        return None

    # A failure with retries left belongs to the retry pass and its backoff, anchored on the
    # failure (not on now) so every scheduler computes the same slot, and also for MANUAL
    # pipelines. The scheduled pass must leave it alone: with the SLA already breached it used
    # to queue attempt 1 at once, so backoff and max_retries never applied.
    retry = retry_after(pipeline, last_run)
    if retry is not None:
        return retry

    # A capped run that stopped at its cap is followed at once, whatever the schedule, MANUAL
    # included, until a run reads to the end. Anchored on that run's end, so every scheduler
    # computes the same slot. Not after a job's step (#213): its job run queues what follows
    # (jobs._pipeline_step), so that none is queued for a job run that has ended.
    if last_run is not None and last_run.job_run_id is None and stopped_at_cap(pipeline, last_run):
        return UpcomingRun(at=_as_utc(last_run.completed_at or last_run.queued_at), attempt=1, kind="continue")

    if pipeline.schedule_type == ScheduleType.MANUAL:
        return None

    # At most one run per pipeline is active (a unique index guarantees it) and runs are only
    # inserted while none is, so the active run is always the newest: the latest run answers
    # this with no query of its own. Clock skew could hide one; the insert then loses to that
    # index and is skipped as a lost race.
    if last_run is not None and last_run.status in ACTIVE_RUN_STATUSES:
        return None

    duration = None
    if last_run and last_run.started_at and last_run.completed_at:
        duration = int((last_run.completed_at - last_run.started_at).total_seconds())

    at = next_run_time(
        schedule_type=pipeline.schedule_type,
        schedule_config=pipeline.schedule_config,
        last_run_queued_at=last_run.queued_at if last_run else None,
        last_run_completed_at=last_run.completed_at if last_run else None,
        last_run_duration_seconds=duration,
        first_run_at=pipeline.created_at,
        last_run_scheduled_for=last_run.scheduled_for if last_run else None,
        schedule_since=pipeline.schedule_since,
    )
    if at is None:
        return None
    return UpcomingRun(at=at, attempt=1, kind="scheduled")
