from datetime import datetime, timezone
from typing import overload

# SQLite returns a DateTime(timezone=True) without its zone, and a caller may send a time without
# one: either is UTC, as every time Ferryman stores and returns is.


@overload
def aware(value: datetime) -> datetime: ...
@overload
def aware(value: None) -> None: ...
def aware(value: datetime | None) -> datetime | None:
    # The same moment with a zone: UTC for one that came without, its own otherwise.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@overload
def in_utc(value: datetime) -> datetime: ...
@overload
def in_utc(value: None) -> None: ...
def in_utc(value: datetime | None) -> datetime | None:
    # The same moment, written in UTC whatever zone it came in.
    if value is None:
        return None
    return aware(value).astimezone(timezone.utc)


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
