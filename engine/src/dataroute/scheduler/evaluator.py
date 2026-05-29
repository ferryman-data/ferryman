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
) -> datetime | None:
    now = datetime.now(timezone.utc)
    last_run_queued_at = _as_utc(last_run_queued_at)
    last_run_completed_at = _as_utc(last_run_completed_at)

    if schedule_type == ScheduleType.MANUAL:
        return None

    if schedule_type == ScheduleType.FIXED_INTERVAL:
        interval = (schedule_config or {}).get("interval_seconds", 3600)
        if last_run_completed_at is None:
            return now
        return last_run_completed_at + timedelta(seconds=interval)

    if schedule_type == ScheduleType.SLA_DRIVEN:
        sla = (schedule_config or {}).get("sla_seconds", 3600)
        min_interval = (schedule_config or {}).get("min_interval_seconds", 60)

        if last_run_queued_at is None:
            return now

        duration = last_run_duration_seconds or 0
        ideal_next = last_run_queued_at + timedelta(seconds=sla - duration)
        min_next = last_run_queued_at + timedelta(seconds=min_interval)

        candidate = max(ideal_next, min_next)
        if candidate <= now:
            return now
        return candidate

    return None
