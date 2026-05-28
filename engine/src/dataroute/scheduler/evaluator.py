from datetime import datetime, timedelta, timezone
from typing import Optional

from dataroute.enums import ScheduleType


def next_run_time(
    schedule_type: ScheduleType,
    schedule_config: Optional[dict],
    last_run_queued_at: Optional[datetime],
    last_run_completed_at: Optional[datetime],
    last_run_duration_seconds: Optional[int],
) -> Optional[datetime]:
    now = datetime.now(timezone.utc)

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
