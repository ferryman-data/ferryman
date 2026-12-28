from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import assert_never

from ferryman.enums import ACTIVE_RUN_STATUSES, CancelCause, PipelineStatus, RunStatus, ScheduleType
from ferryman.scheduler.times import next_time
from ferryman.utc import in_utc


def sla_seconds(schedule_config: dict | None) -> int:
    # How stale an SLA_DRIVEN pipeline's data may get; the SLA alert reads the same default.
    return (schedule_config or {}).get("sla_seconds", 3600)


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
    first_run_at = in_utc(first_run_at)
    last_run_queued_at = in_utc(last_run_queued_at)
    last_run_completed_at = in_utc(last_run_completed_at)

    match schedule_type:
        case ScheduleType.MANUAL:
            return None

        case ScheduleType.FIXED_INTERVAL:
            interval = (schedule_config or {}).get("interval_seconds", 3600)
            if last_run_queued_at is None:
                return first_run_at
            # A run that ended without completed_at (canceled while queued) anchors on its
            # queue time; first_run_at would repeat the first run's slot, which the dedup index
            # then refuses on every tick.
            return (last_run_completed_at or last_run_queued_at) + timedelta(seconds=interval)

        case ScheduleType.SLA_DRIVEN:
            sla = sla_seconds(schedule_config)
            min_interval = (schedule_config or {}).get("min_interval_seconds", 60)

            if last_run_queued_at is None:
                return first_run_at

            duration = last_run_duration_seconds or 0
            ideal_next = last_run_queued_at + timedelta(seconds=sla - duration)
            min_next = last_run_queued_at + timedelta(seconds=min_interval)

            return max(ideal_next, min_next)

        case ScheduleType.TIME_OF_DAY:
            # The first set time after the latest of: when the pipeline was made, when its schedule
            # was last set (a time added at 15:00 for 14:00 is tomorrow's, never a run at once), and
            # the latest run. Of that run, the later of when it was queued and the slot it took: a
            # scheduler whose clock runs ahead of the database's queues a slot just before it by
            # queued_at, and the slot after queued_at alone would be that slot again, refused by the
            # dedup index on every tick. A time missed (the scheduler down, the pipeline paused, a
            # run still going) is therefore due at once, and several missed are one run.
            anchors = [first_run_at, in_utc(schedule_since), last_run_queued_at, in_utc(last_run_scheduled_for)]
            return next_time(schedule_config or {}, max(at for at in anchors if at is not None))

        case _:
            assert_never(schedule_type)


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
    failed_at = in_utc(last_run.completed_at or last_run.queued_at)
    delay = pipeline.retry_delay_seconds * (2 ** (last_run.attempt - 1))
    at = failed_at + timedelta(seconds=delay)
    if at.second == 0 and at.microsecond == 0:
        # Never on a whole minute, which can be a set time: a retry canceled while it waited keeps
        # its slot (uix_pipeline_run_scheduled), and that set time would be refused on every tick.
        at += timedelta(microseconds=1)
    return UpcomingRun(at=at, attempt=last_run.attempt + 1, kind="retry")


def left_more(last_run) -> bool:
    # Whether a successful run stopped at its cap: it keeps where it stopped in its checkpoint.
    return last_run.status == RunStatus.SUCCEEDED and (last_run.checkpoint_data or {}).get("resume") is not None


def stopped_at_cap(pipeline, last_run) -> bool:
    # Whether a capped run that stopped at its cap is followed at once by one that carries on
    # from there. Not with a restart pending: that run reads from elsewhere, and was asked for at
    # once or on the schedule. Nor from a run before the pipeline last moved: the next run won't
    # read its checkpoint (checkpoints.since_move).
    moved_at = in_utc(pipeline.moved_at)
    return (
        pipeline.restart_id is None
        and left_more(last_run)
        and (moved_at is None or in_utc(last_run.queued_at) >= moved_at)
    )


# What cancels a queued run without anyone meaning to end what it was part of.
PUT_OFF = frozenset({CancelCause.PAUSE, CancelCause.EDIT, CancelCause.RESTART, CancelCause.MOVE})


def part_put_off(pipeline, last_run) -> bool:
    # Whether the run a pause (an edit, a disable) canceled while it was queued was to carry on a
    # pass that capped runs have begun (Pipeline.backfill) and none has finished.
    return (
        pipeline.restart_id is None
        and pipeline.backfill is not None
        and last_run.status == RunStatus.CANCELED
        and last_run.cancel_cause in PUT_OFF | {CancelCause.DISABLE}
    )


def a_jobs_step(run) -> bool:
    # A run its job run queued, which alone retries it and queues what follows it (jobs.owed): the
    # pipeline's own rule never does, once that job run has ended or its job is deleted either.
    return run.job_run_id is not None or run.job_deleted


def _slot_taken(run) -> datetime | None:
    # A retry canceled while it waited out its backoff never came to its slot: the set times from
    # the cancel on are still to run. A first attempt's slot is a set time, which it took whatever
    # became of it.
    slot, ended = in_utc(run.scheduled_for), in_utc(run.completed_at)
    if run.status == RunStatus.CANCELED and run.attempt > 1 and slot is not None and ended is not None:
        return min(slot, ended)
    return slot


def upcoming_run(pipeline, last_run) -> UpcomingRun | None:
    # The one rule for what the scheduler queues next, read by both of its passes and by the
    # API's "next run": a second copy would drift, and a wrong prediction is worse than none.
    if pipeline.status != PipelineStatus.ACTIVE:
        return None

    # A failure with retries left belongs to the retry pass and its backoff, anchored on the
    # failure (not on now) so every scheduler computes the same slot, and also for MANUAL
    # pipelines. The scheduled pass must leave it alone: with the SLA already breached it used
    # to queue attempt 1 at once, so backoff and max_retries never applied. Not a job's step: its
    # job run retries it, and a pipeline taken out of the job since goes on by its own schedule.
    own = last_run is not None and not a_jobs_step(last_run)
    retry = retry_after(pipeline, last_run) if own else None
    if retry is not None:
        return retry

    # A capped run that stopped at its cap is followed at once, whatever the schedule, MANUAL
    # included, until a run reads to the end. Anchored on that run's end, so every scheduler
    # computes the same slot. Not after a job's step (#213): its job run queues what follows
    # (jobs._pipeline_step), so that none is queued for a job run that has ended.
    if own and stopped_at_cap(pipeline, last_run):
        return UpcomingRun(at=in_utc(last_run.completed_at or last_run.queued_at), attempt=1, kind="continue")
    # And so is a part canceled before it ran, once the pipeline is back: under MANUAL nothing else
    # would ever finish the pass. Its attempt is the one it was, which it never spent.
    if own and part_put_off(pipeline, last_run):
        at = in_utc(last_run.completed_at or last_run.queued_at)
        return UpcomingRun(at=at, attempt=last_run.attempt, kind="continue")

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
        last_run_scheduled_for=_slot_taken(last_run) if last_run else None,
        schedule_since=pipeline.schedule_since,
    )
    if at is None:
        return None
    return UpcomingRun(at=at, attempt=1, kind="scheduled")
