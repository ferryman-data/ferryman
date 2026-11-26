from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def parse_time(text: str) -> time:
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def _instants(day: date, times: list[time], zone: ZoneInfo) -> list[datetime]:
    # fold=0 throughout: a local time that happens twice (clocks set back) is its first
    # occurrence, and one the clocks skip is read with the offset from before the change, which
    # lands later by what the clocks moved, 24 hours after the day before's. Each runs once.
    return [datetime.combine(day, at, tzinfo=zone).astimezone(timezone.utc) for at in times]


def next_time(schedule_config: dict, after: datetime) -> datetime:
    # The first set time strictly after `after`, a function of the schedule and that instant
    # alone: every scheduler computes the same slot from the same latest run.
    zone = ZoneInfo(schedule_config["time_zone"])
    times = [parse_time(text) for text in schedule_config["times"]]
    days = schedule_config.get("days") or DAYS
    start = after.astimezone(zone).date()
    # From the day before: a time the clocks skip at midnight lands on the next date. Any eight
    # days in a row hold every weekday.
    for offset in range(-1, 9):
        day = start + timedelta(days=offset)
        if DAYS[day.weekday()] not in days:
            continue
        later = [at for at in _instants(day, times, zone) if at > after]
        if later:
            return min(later)
    raise ValueError("No set time in the next eight days")
