from datetime import datetime, timedelta, timezone

from dataroute.enums import ScheduleType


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
        # A run that ended without completed_at (cancelled while queued) anchors on its
        # queue time; first_run_at would repeat the first run's slot, which the dedup index
        # then refuses on every tick.
        return (last_run_completed_at or last_run_queued_at) + timedelta(seconds=interval)

    if schedule_type == ScheduleType.SLA_DRIVEN:
        sla = (schedule_config or {}).get("sla_seconds", 3600)
        min_interval = (schedule_config or {}).get("min_interval_seconds", 60)

        if last_run_queued_at is None:
            return first_run_at

        duration = last_run_duration_seconds or 0
        ideal_next = last_run_queued_at + timedelta(seconds=sla - duration)
        min_next = last_run_queued_at + timedelta(seconds=min_interval)

        return max(ideal_next, min_next)

    return None
