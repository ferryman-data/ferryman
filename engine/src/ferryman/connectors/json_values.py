import functools
import json
import math
import struct
from datetime import date, datetime, time
from decimal import Decimal
from typing import cast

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
    return json.dumps(_whole(str(value)).replace("\x00", ""))


# JSON may write half of the pair that makes an emoji (\ud83d), which is no character: no database
# stores it, and one refuses the whole load for it with no word of the row.
HALF_CHARACTER = "text with half of a character (an unpaired surrogate)"


def _whole(text: str) -> str:
    # ValueError, an encoding's own, for text with half a character in it.
    if not text.isascii():
        text.encode()
    return text


def _base(pg_type: str) -> str:
    return pg_type.split("(")[0]


_INTEGERS = ("smallint", "integer", "bigint")
_FLOATS = ("real", "double precision")


def _wider(a: str | None, b: str | None) -> str | None:
    # The type that holds every value of both, when files disagree; text when nothing narrower does.
    # A double holds no more than 53 bits of a whole number, so it holds an integer and not a bigint.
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
        return "numeric" if {"bigint", "numeric"} & {ba, bb} else "double precision"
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
        try:
            _whole(value)
        except ValueError:
            return HALF_CHARACTER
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


@functools.lru_cache(maxsize=256)
def _digits(pg_type: str) -> tuple[int, int] | None:
    # A numeric's precision and scale; None for one with neither, which holds any number.
    if "(" not in pg_type:
        return None
    precision, _, scale = pg_type[pg_type.index("(") + 1 : -1].partition(",")
    return int(precision), int(scale or 0)


def _numeric_holds(value: Decimal, digits: tuple[int, int]) -> bool:
    # Whether a numeric of this precision and scale holds the value whole. Zeros past the scale
    # are no loss. PostgreSQL's holds NaN and no infinity, which only one without them does.
    if not value.is_finite() or not value:
        return not value.is_infinite()
    precision, scale = digits
    past = -scale - cast(int, value.as_tuple().exponent)
    return value.adjusted() < precision - scale and (past <= 0 or not any(value.as_tuple().digits[-past:]))


def _float_holds(value: int | float | Decimal, base: str) -> bool:
    # Whether a float of this width holds the value: a whole number or a real's exactly, a decimal
    # as the double's shortest text gives it back.
    if isinstance(value, float) and (base == "double precision" or not math.isfinite(value)):
        return True
    try:
        held = float(value)
        if base == "real":
            return struct.unpack("f", struct.pack("f", held))[0] == value
    except OverflowError:
        return False
    if isinstance(value, Decimal):
        return not value.is_finite() or Decimal(repr(held)) == value
    return held == value


def _fit(value, pg_type: str):
    # The value as the column's type takes it; ValueError when it doesn't fit, which a file
    # outside the sampled ones can do.
    if value is None:
        return None
    base = _base(pg_type)
    if base == "text":
        if isinstance(value, str):
            return _whole(value)
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        if isinstance(value, bytes):
            return "\\x" + value.hex()
        if isinstance(value, (bool, int, float, Decimal, dict, list, tuple)):
            return _json_text(value)
        # A Parquet UUID or duration: its own text, never JSON's, which puts it in quotes.
        return str(value)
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
    if base == "numeric" and isinstance(value, (int, float, Decimal)):
        if isinstance(value, float):
            value = Decimal(repr(value))
        digits = _digits(pg_type)
        if digits is None or _numeric_holds(Decimal(value), digits):
            return value
        raise ValueError
    if base in _FLOATS and isinstance(value, (int, float, Decimal)) and _float_holds(value, base):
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
