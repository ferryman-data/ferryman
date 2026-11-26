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
    # From the day before, and the earliest of every day's, never the first day that has one: a
    # time the clocks skip lands later, past midnight onto the next date or past that date's
    # first time. Any eight days in a row hold every weekday.
    later = [
        at
        for offset in range(-1, 9)
        if DAYS[(day := start + timedelta(days=offset)).weekday()] in days
        for at in _instants(day, times, zone)
        if at > after
    ]
    if not later:
        raise ValueError("No set time in the next eight days")
    return min(later)


def same_schedule(one: dict | None, other: dict | None) -> bool:
    # Whether two TIME_OF_DAY configs set the same times: the order of a list, and every day
    # listed or left out, change nothing.
    def normal(config: dict | None) -> tuple:
        config = config or {}
        return (
            sorted(config.get("times") or []),
            config.get("time_zone"),
            sorted(set(config.get("days") or DAYS)),
        )

    return normal(one) == normal(other)
