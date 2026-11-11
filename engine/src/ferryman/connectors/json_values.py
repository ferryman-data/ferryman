import json
import math
from datetime import date, datetime, time
from decimal import Decimal

from ferryman.connectors.base import JsonText

# How a source of JSON values (Blob Storage's JSON files, Cosmos DB's documents) types its columns
# from the values it samples, and fits each value to the type it worked out.

_INT_RANGES = {"smallint": 1 << 15, "integer": 1 << 31, "bigint": 1 << 63}


def _json_text(value) -> str:
    # JSON as written by hand: json.dumps can't keep a Decimal a number, and parsing JSON Lines
    # with Decimals is what keeps 0.1 from becoming 0.1000000000000000055. U+0000 is dropped,
    # since Postgres's jsonb refuses it.
    if isinstance(value, dict):
        return "{" + ",".join(f"{_json_text(str(k))}:{_json_text(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_json_text(v) for v in value) + "]"
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else json.dumps(str(value))
    if isinstance(value, float):
        return json.dumps(value) if math.isfinite(value) else json.dumps(str(value))
    if isinstance(value, (datetime, date, time)):
        return json.dumps(value.isoformat())
    if isinstance(value, bytes):
        return json.dumps("\\x" + value.hex())
    return json.dumps(str(value).replace("\x00", ""))


def _base(pg_type: str) -> str:
    return pg_type.split("(")[0]


_INTEGERS = ("smallint", "integer", "bigint")
_FLOATS = ("real", "double precision")


def _wider(a: str | None, b: str | None) -> str | None:
    # The type that holds both, when files disagree; text when nothing narrower does.
    if a is None or a == b:
        return b
    if b is None:
        return a
    ba, bb = _base(a), _base(b)
    if ba in _INTEGERS and bb in _INTEGERS:
        return max(ba, bb, key=_INTEGERS.index)
    numbers = (*_INTEGERS, "numeric")
    if ba in numbers and bb in numbers:
        return "numeric"
    if ba in (*numbers, *_FLOATS) and bb in (*numbers, *_FLOATS):
        return "double precision"
    return "text"


def _json_type(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "bigint" if -(1 << 63) <= value < (1 << 63) else "numeric"
    if isinstance(value, Decimal):
        return "numeric"
    if isinstance(value, str):
        return "text"
    return "jsonb"


def _kind(value) -> str:
    # What a value is, for an error message: the message goes out in alerts, so it says the kind
    # of value a column held and never the value.
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, int):
        return "a whole number"
    if isinstance(value, (float, Decimal)):
        return "a decimal number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, dict):
        return "an object"
    if isinstance(value, (list, tuple)):
        return "a list"
    if isinstance(value, datetime):
        return "a timestamp"
    if isinstance(value, date):
        return "a date"
    if isinstance(value, time):
        return "a time"
    if isinstance(value, bytes):
        return "binary data"
    return "a value"


def _fit(value, pg_type: str):
    # The value as the column's type takes it; ValueError when it doesn't fit, which a file
    # outside the sampled ones can do.
    if value is None:
        return None
    base = _base(pg_type)
    if base == "text":
        if isinstance(value, str):
            return value
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, bytes):
            return "\\x" + value.hex()
        return _json_text(value)
    if base == "jsonb":
        return JsonText(_json_text(value))
    if isinstance(value, bool):
        if base == "boolean":
            return value
        raise ValueError
    if base in _INT_RANGES:
        if isinstance(value, int) and -_INT_RANGES[base] <= value < _INT_RANGES[base]:
            return value
        raise ValueError
    if base == "numeric" and isinstance(value, (int, Decimal)):
        return value
    if base in _FLOATS and isinstance(value, (int, float, Decimal)):
        return value
    if base == "timestamp with time zone" and isinstance(value, datetime) and value.tzinfo is not None:
        return value
    if base == "timestamp without time zone" and isinstance(value, datetime) and value.tzinfo is None:
        return value
    if base == "date" and isinstance(value, date) and not isinstance(value, datetime):
        return value
    if base == "time without time zone" and isinstance(value, time):
        return value
    if base == "bytea" and isinstance(value, bytes):
        return value
    raise ValueError
