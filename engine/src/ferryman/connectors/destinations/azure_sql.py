import hashlib
import json
import logging
import math
import re
import struct
import threading
import time as time_module
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Context, Decimal
from typing import Any, cast

from ferryman import cloud
from ferryman.connectors.arrow_hex import bytes_of
from ferryman.connectors.base import (
    ALWAYS_CURATED,
    CURATED,
    FIRST_SEEN_AT,
    KEPT,
    REFILLING,
    REFILLING_MARK,
    RUN_ID,
    STAGING_PREFIX,
    AccessCheck,
    CatalogColumn,
    SchemaChanges,
    SourceSchema,
    TableDescription,
    WriteResult,
    changes_applied,
    data_loss,
    exact_text,
    inside_json,
    kept_mark,
    kept_name,
    marks_rows,
    merged,
    refuse_empty_snapshot,
    refuse_lineage_type,
    refuse_rebuild,
    removes_rows,
)
from ferryman.connectors.column_type import parse
from ferryman.connectors.endpoints import check_endpoint
from ferryman.connectors.server_text import PG_BYTES as _PG_BYTES
from ferryman.connectors.server_text import PG_DATE as _PG_DATE
from ferryman.connectors.server_text import PG_DATETIME as _PG_DATETIME
from ferryman.connectors.server_text import PG_DECIMAL as _PG_DECIMAL
from ferryman.connectors.server_text import PG_FLOAT as _PG_FLOAT
from ferryman.connectors.server_text import PG_TIME as _PG_TIME
from ferryman.connectors.server_text import PG_UUID as _PG_UUID
from ferryman.connectors.server_text import PG_WHOLE as _PG_WHOLE
from ferryman.connectors.server_text import in_form as _in_form
from ferryman.connectors.sqlserver import (
    GuardedCursor,
    _qi,
    connection_schema,
    open_bulk_connection,
    open_connection,
    schema_access,
)
from ferryman.connectors.warehouse import WarehouseDestination
from ferryman.enums import DataLossKind, DeleteStrategy, ParameterType, SchemaChangeKind, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value, render
from ferryman.records import Batch, Record

log = logging.getLogger(__name__)

# The final table's curated columns, as on Postgres: when Ferryman wrote the row, and when it
# saw the row missing from a snapshot (NULL while live).
_CURATED_TS = "_extracted_at"
_CURATED_DELETED = "_deleted_at"
# The lineage columns a pipeline may choose (#451), with their types.
_LINEAGE_TYPES = {RUN_ID: "uniqueidentifier", FIRST_SEEN_AT: "datetimeoffset(6)"}
# SQL Server refuses a name past 128 characters rather than cutting it.
MAX_NAME_CHARS = 128
# The default collation (SQL_Latin1_General_CP1_CI_AS) compares 'abc' and 'ABC' as equal, so a
# text key under it would make two source rows one: key columns are binary-collated.
_KEY_COLLATION = "Latin1_General_100_BIN2"
# A text or binary key column: an index can't hold (max). 450 characters is the 900 bytes a
# clustered key holds.
_KEY_TEXT = "nvarchar(450)"
_KEY_BINARY = "varbinary(900)"
# A rebuild's markers (base.REFILLING, KEPT), kept on the columns as an extended property of
# this name, as Postgres keeps them in column comments: see PostgresDestination._rebuild_column.
# The product's old name: these values are stored on users' tables, so renaming them would hide
# a rebuild in progress.
_MARK = "DataRoute"

_INT_RANK = {"tinyint": 0, "smallint": 1, "int": 2, "bigint": 3}
_INT_DIGITS = {"tinyint": 3, "smallint": 5, "int": 10, "bigint": 19}
_TEXT = ("nvarchar", "nchar", "varchar", "char")
_TEMPORAL = ("date", "time", "datetime2", "datetimeoffset", "datetime", "smalldatetime")
_FRACTIONAL = ("time", "datetime2", "datetimeoffset")


def _sql_error(exc: Exception) -> str:
    # pyodbc's error is (SQLSTATE, the driver's message): the message, for a SQL step's error.
    return str(exc.args[1]) if len(exc.args) > 1 else str(exc)


def _base(sqltype: str) -> str:
    return sqltype.split("(", 1)[0].strip().lower()


def _params(sqltype: str) -> list:
    m = re.search(r"\(([^)]*)\)", sqltype)
    if not m:
        return []
    return [p.strip() for p in m.group(1).split(",")]


def _length(sqltype: str):
    # A char/binary length, or None for (max).
    params = _params(sqltype)
    if not params or params[0].lower() == "max":
        return None
    return int(params[0])


def _target_type(pg_type: str, key: bool = False) -> str:
    # The SQL Server type a source column (named in canonical Postgres types, SourceSchema) is
    # written as. Anything without an equivalent is text.
    t = parse(pg_type)
    # A time or timestamp's fractional seconds: Postgres keeps 6 by default, SQL Server at most 7.
    fraction = min(t.fraction or 0, 7)
    if t.array or t.json:
        out = "nvarchar(max)"
    elif t.integer:
        out = {"smallint": "smallint", "integer": "int", "bigint": "bigint"}[t.name]
    elif t.numeric:
        declared = t.decimal
        if declared is None:
            out = "decimal(38,18)"
        elif declared[1] < 0:
            # Postgres rounds to tens or hundreds before the point: p - s digits, all whole.
            out = f"decimal({min(declared[0] - declared[1], 38)},0)"
        else:
            precision = min(declared[0], 38)
            out = f"decimal({precision},{min(declared[1], precision)})"
    elif t.named("real"):
        out = "real"
    elif t.named("double precision"):
        out = "float"
    elif t.named("boolean"):
        out = "bit"
    elif t.kind("character varying"):
        n = t.length
        out = f"nvarchar({n})" if n is not None and n <= 4000 else "nvarchar(max)"
    elif t.kind("character", "bpchar"):
        n = t.length or 1
        out = f"nchar({n})" if n <= 4000 else "nvarchar(max)"
    elif t.named("date"):
        out = "date"
    elif t.timestamp:
        out = f"{'datetimeoffset' if t.zoned else 'datetime2'}({fraction})"
    elif t.time and not t.zoned:
        out = f"time({fraction})"
    elif t.named("uuid"):
        out = "uniqueidentifier"
    elif t.named("bytea"):
        out = "varbinary(max)"
    else:
        out = "nvarchar(max)"
    if key:
        if _base(out) in _TEXT and (_length(out) is None or _length(out) > 450):
            out = _KEY_TEXT
        elif out == "varbinary(max)":
            out = _KEY_BINARY
    return out


def _format_type(type_name: str, max_length: int, precision: int, scale: int) -> str:
    # A column's type as sys.columns describes it, written as _target_type writes types.
    # A type the server won't name is one nothing here converts into or widens.
    t = (type_name or "unknown").lower()
    if t in ("nvarchar", "nchar"):
        return f"{t}(max)" if max_length == -1 else f"{t}({max_length // 2})"
    if t in ("varchar", "char", "varbinary", "binary"):
        return f"{t}(max)" if max_length == -1 else f"{t}({max_length})"
    if t in ("decimal", "numeric"):
        return f"decimal({precision},{scale})"
    if t in _FRACTIONAL:
        return f"{t}({scale})"
    return t


def _catalog_type(type_name: str, max_length: int, precision: int, scale: int) -> str:
    # As the Catalog shows it: by the name the column was declared with. _format_type writes numeric
    # as decimal, the one name the destination's type comparisons use.
    formatted = _format_type(type_name, max_length, precision, scale)
    if type_name.lower() == "numeric":
        return "numeric" + formatted[len("decimal") :]
    return formatted


def _is_widening(current: str, target: str) -> bool:
    # target holds every value of current: the same rules as the Postgres destination's.
    cb, tb = _base(current), _base(target)
    if cb in _INT_RANK and tb in _INT_RANK:
        return _INT_RANK[tb] > _INT_RANK[cb]
    if cb in _INT_RANK and tb == "decimal":
        p, s = (int(x) for x in _params(target))
        return p - s >= _INT_DIGITS[cb]
    if cb == tb == "decimal":
        (cp, cs), (tp, ts) = ((int(x) for x in _params(current)), (int(x) for x in _params(target)))
        return tp - ts >= cp - cs and ts >= cs
    # Unicode text holds what a code page's does, never the other way: the rule read the wrong
    # way round, so an existing varchar column passed for holding every nvarchar value, and a
    # character outside its code page was stored as "?" by a run that SUCCEEDED (#255).
    if cb in _TEXT and tb in _TEXT and (tb.startswith("n") or not cb.startswith("n")):
        cl, tl = _length(current), _length(target)
        if tl is None:
            return True
        return cl is not None and tl >= cl
    if cb in ("varbinary", "binary") and tb == "varbinary":
        cl, tl = _length(current), _length(target)
        return tl is None or (cl is not None and tl >= cl)
    if cb == "real" and tb == "float":
        return True
    if cb == tb and cb in _FRACTIONAL:
        return int(_params(target)[0]) >= int(_params(current)[0])
    return False


def _unicode_of(current: str, target: str) -> str:
    # The type an existing code-page column (varchar, char) takes for a Unicode target: as long
    # as the longer of the two, so it keeps every value it has and holds every one the source
    # sends. A shorter target alone would be no widening, and a rebuild.
    if _base(current) not in ("varchar", "char") or _base(target) not in ("nvarchar", "nchar"):
        return target
    # Always nvarchar, for an nchar target too: converting into nchar(n) pads every value
    # (_keeps_values), so it was no widening and went to a rebuild.
    cl, tl = _length(current), _length(target)
    if cl is None or tl is None or max(cl, tl) > 4000:
        return "nvarchar(max)"
    return f"nvarchar({max(cl, tl)})"


def _keeps_values(current: str, target: str) -> bool:
    # Converting into nchar(n) pads every value of another type with spaces; a round trip can't
    # see it, since converting back trims them.
    return not (_base(target) == "nchar" and _base(current) != "nchar")


def _style(sqltype: str) -> str:
    # The CONVERT style staging's text is written in: ISO 8601 for dates and times, 0x hex for
    # binary. None for the rest, whose text form needs none.
    b = _base(sqltype)
    if b in _TEMPORAL:
        return ", 126"
    if b in ("varbinary", "binary"):
        return ", 1"
    return ""


def _text(value, digits: int = 6) -> str | None:
    # A source value as the text staging holds, in the form _style's CONVERT reads. A time keeps
    # `digits` fractional digits, its final column's, cut as the source once cut every one (a key
    # column kept at six stays the key it was); CONVERT would round them.
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (datetime, time)):
        return exact_text(value, digits)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "0x" + bytes(value).hex()
    if isinstance(value, (list, dict)):
        return json.dumps(value, default=inside_json)
    return str(value)


def _kept_name(column: str, taken: set[str], day: date | None = None) -> str:
    # The column cut to SQL Server's 128 characters.
    return kept_name(column, taken, lambda column, tail: column[: MAX_NAME_CHARS - len(tail)], day=day)


def _unique_index_name(table: str) -> str:
    return "dr_uk_" + hashlib.sha1(table.encode()).hexdigest()[:16]


# A staging column still held as text, when it isn't unbounded: a bulk copy sends an
# nvarchar(max) column a third as fast as a bounded one, whatever its values hold.
_STAGE_BOUNDED = "nvarchar(4000)"
# The final column types staged as text and bounded: nothing longer converts into one.
_SHORT_TEXT = ("money", "numeric", *_TEMPORAL)
# A bulk copy is one Arrow batch, which ends at about this many characters at first: a few
# megabytes, so a copy is over in seconds on a slow link too, and one whose connection dropped is
# cheap to send again. Every copy signs in again, so a run whose copies are quick doubles the
# next one's size, and one whose copies are slow halves it (_Stage.fit).
_STAGE_CHARS = 4 * 1024 * 1024
_MOST_STAGE_CHARS = 32 * 1024 * 1024
_LEAST_STAGE_CHARS = 1024 * 1024
_QUICK_COPY_SECONDS = 2
_SLOW_COPY_SECONDS = 10
# A write's last rows go with the copy before them while they are under this share of a copy's
# size, one in four: a copy of their own would sign in again for a few rows.
_TAIL_SHARE = 4
# How many times a copy is sent before its write fails, when the connection dropped under it.
_COPY_ATTEMPTS = 3
# What the driver says of a connection that ended under a copy, with no error of SQL Server's:
# closed while it waited for the answer, or while it was still sending.
_DROPPED = ("Connection closed", "IO error")
# A bulk copy can't be canceled (cancel() reaches only a statement), so it is bounded: a batch
# takes seconds, and one still going after this long is a connection that died.
_BULK_TIMEOUT_SECONDS = 300
# A merge finds the staged keys in the final table by its key's index while the stage holds at
# most this share of the table's rows, one in two (_seeking).
_SEEK_SHARE = 2
# A pipeline's `lock` (target_schema): what its writes lock in the table they write.
AUTOMATIC_LOCK = "automatic"
TABLE_LOCK = "table"

_INT_BOUNDS = {
    "tinyint": (0, 255),
    "smallint": (-(1 << 15), (1 << 15) - 1),
    "int": (-(1 << 31), (1 << 31) - 1),
    "bigint": (-(1 << 63), (1 << 63) - 1),
}
# Wider than a decimal's 38 digits: the default context's 28 fails a value that fits.
_WIDE = Context(prec=80)
# A value that arrives as text for a typed column (a change read's date, a source's own text for
# a value its driver can't hold) is read only in these forms, never by a looser parser.
_WHOLE = re.compile(r"[+-]?\d+\Z")
_PLAIN_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)\Z")
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\Z")
_UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_ISO_DATE = re.compile(r"\d{4}-\d\d-\d\d\Z")
_ISO_TIME = re.compile(r"\d\d:\d\d(:\d\d(\.\d+)?)?\Z")
_ISO_DATETIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d(:?\d\d)?)?\Z")
_HEX = re.compile(r"0[xX]([0-9a-fA-F]{2})*\Z")


def _is_typed(final_type: str) -> bool:
    # Whether staging holds a final column of this type as that very type, so the merge reads it
    # with no conversion: the types a bulk copy carries exactly. The rest are staged as text and
    # converted by the merge, as every column once was: a datetimeoffset (a bulk copy stores every
    # one at +00:00), a time of seven digits (more than a bulk copy's microseconds), a code-page
    # column (varchar, char), and any type Ferryman never makes.
    base = _base(final_type)
    if base in ("datetime2", "time"):
        return int(_params(final_type)[0]) <= 6
    return base in (*_INT_BOUNDS, "bit", "decimal", "float", "real", "date", "uniqueidentifier", "varbinary") or (
        base in ("nvarchar", "nchar")
    )


def _staging_type(final_type: str) -> str:
    # The staging column for a final column of this type: the type itself (_is_typed), else text
    # the merge converts, bounded when no longer value could be written to the final column.
    if _is_typed(final_type):
        return final_type
    return _STAGE_BOUNDED if _base(final_type) in _SHORT_TEXT else "nvarchar(max)"


def _too_long(column: str, final_type: str) -> str:
    n = _length(final_type)
    if n is not None and _base(final_type) in ("nvarchar", "nchar"):
        return f"A value of column {column} is longer than the destination column's {n} characters."
    if n is not None and _base(final_type) == "varbinary":
        return f"A value of column {column} is longer than the destination column's {n} bytes."
    return _unfit(column, final_type)


def _unfit(column: str, final_type: str) -> str:
    return f"A value of column {column} doesn't fit the destination column's type, {final_type}."


class _TooLong(ValueError):
    pass


def _cut(microsecond: int, digits: int) -> int:
    step = 10 ** (6 - digits)
    return microsecond // step * step


def _as_whole(low: int, high: int) -> Callable[[Any], Any]:
    def convert(value: Any) -> int:
        if type(value) is not int:
            if isinstance(value, int):
                value = int(value)
            elif isinstance(value, str) and _WHOLE.match(value):
                value = int(value)
            elif isinstance(value, Decimal) and _WHOLE.match(format(value, "f")):
                value = int(value)
            else:
                raise ValueError
        if low <= value <= high:
            return value
        raise ValueError

    return convert


def _as_bit(value: Any) -> bool:
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str) and value.lower() in ("1", "true"):
        return True
    if isinstance(value, str) and value.lower() in ("0", "false"):
        return False
    raise ValueError


def _as_decimal(precision: int, scale: int) -> Callable[[Any], Any]:
    quantum = Decimal(1).scaleb(-scale)
    limit = Decimal(10) ** (precision - scale)

    def convert(value: Any) -> Decimal:
        if isinstance(value, Decimal):
            number = value
        elif isinstance(value, int):
            number = Decimal(int(value))
        elif isinstance(value, float):
            number = Decimal(repr(value))
        elif isinstance(value, str) and _PLAIN_NUMBER.match(value):
            number = Decimal(value)
        else:
            raise ValueError
        if not number.is_finite():
            raise ValueError
        # Half away from zero, as CONVERT rounded the text once staged in its place.
        out = number.quantize(quantum, rounding=ROUND_HALF_UP, context=_WIDE)
        # Never abs(), which rounds to the thread's context: 28 digits of a decimal's 38.
        if out.copy_abs() >= limit:
            raise ValueError
        return out

    return convert


def _as_float(single: bool) -> Callable[[Any], Any]:
    def convert(value: Any) -> float:
        if type(value) is not float:
            if isinstance(value, (int, float, Decimal)) or (isinstance(value, str) and _NUMBER.match(value)):
                value = float(value)
            else:
                raise ValueError
        # A NaN is no value of the column, and an infinity none either.
        if value != value or value in (math.inf, -math.inf):
            raise ValueError
        # Past a real's largest once rounded to one: Arrow would make it an infinity.
        if single and struct.unpack("f", struct.pack("f", value))[0] in (math.inf, -math.inf):
            raise ValueError
        return value

    return convert


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        if _ISO_DATE.match(value):
            return date.fromisoformat(value)
        if _ISO_DATETIME.match(value):
            return datetime.fromisoformat(value).date()
    raise ValueError


def _as_datetime(digits: int) -> Callable[[Any], Any]:
    def convert(value: Any) -> datetime:
        if isinstance(value, str):
            if not (_ISO_DATETIME.match(value) or _ISO_DATE.match(value)):
                raise ValueError
            value = datetime.fromisoformat(value)
        elif not isinstance(value, datetime):
            if not isinstance(value, date):
                raise ValueError
            value = datetime(value.year, value.month, value.day)
        # The time on its own clock, as CONVERT read a text with an offset into a datetime2, cut
        # to the column's digits, never rounded (exact_text).
        return datetime(
            value.year, value.month, value.day, value.hour, value.minute, value.second, _cut(value.microsecond, digits)
        )

    return convert


def _as_time(digits: int) -> Callable[[Any], Any]:
    def convert(value: Any) -> time:
        if isinstance(value, str):
            if not _ISO_TIME.match(value):
                raise ValueError
            value = time.fromisoformat(value)
        elif isinstance(value, datetime):
            value = value.time()
        elif not isinstance(value, time):
            raise ValueError
        return time(value.hour, value.minute, value.second, _cut(value.microsecond, digits))

    return convert


def _as_uuid(value: Any) -> str:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, str) and _UUID.match(value):
        return value
    raise ValueError


def _as_binary(longest: int | None) -> Callable[[Any], Any]:
    def convert(value: Any) -> bytes:
        if isinstance(value, (bytes, bytearray, memoryview)):
            out = bytes(value)
        elif isinstance(value, str) and _HEX.match(value):
            out = bytes.fromhex(value[2:])
        else:
            raise ValueError
        if longest is not None and len(out) > longest:
            raise _TooLong
        return out

    return convert


@dataclass
class _Staged:
    # One staging column: how a value becomes what its Arrow column holds, and the column's
    # refusals, which name the column and its type, never the value.
    name: str
    arrow: Callable[[Any], Any]
    convert: Callable[[Any], Any]
    unfit: str
    too_long: str
    # For a column of text: the most UTF-16 units it takes, None for no limit.
    units: int | None = None
    text: bool = False
    # How a batch's column of a source's text (the key: BaseSource.batch_text) becomes the Arrow
    # column `convert` makes of a record's values (_from_text). A text with no entry keeps a read
    # of it on records. `source` is the source column's type, which says what form the text has.
    source: str | None = None
    reads: dict[str, Callable[[Any], Any]] = field(default_factory=dict)
    # A column held as plain text, whatever was written: a batch's text goes in as it is.
    plain: bool = False


def _staged(name: str, staging_type: str, final_type: str | None, digits: int) -> _Staged:
    # How staging column `name`, of `staging_type`, is filled. `final_type` words its refusals;
    # an instance that didn't make the staging table has only the staging column's own.
    base = _base(staging_type)
    said = final_type or staging_type
    unfit, too_long = _unfit(name, said), _too_long(name, said)
    if base in ("nvarchar", "nchar") or not _is_typed(staging_type):
        units = _length(staging_type) if base in ("nvarchar", "nchar") else None
        if final_type is None and units is not None:
            too_long = f"A value of column {name} is longer than the destination column holds."
        return _Staged(
            name,
            (lambda pa: pa.large_string()) if units is None else (lambda pa: pa.string()),
            lambda value: _text(value, digits),
            unfit,
            too_long,
            units,
            text=True,
        )
    if base in _INT_BOUNDS:
        return _Staged(name, lambda pa: pa.int64(), _as_whole(*_INT_BOUNDS[base]), unfit, too_long)
    if base == "bit":
        return _Staged(name, lambda pa: pa.bool_(), _as_bit, unfit, too_long)
    if base == "decimal":
        precision, scale = (int(x) for x in _params(staging_type))
        return _Staged(name, lambda pa: pa.decimal128(precision, scale), _as_decimal(precision, scale), unfit, too_long)
    if base == "float":
        return _Staged(name, lambda pa: pa.float64(), _as_float(single=False), unfit, too_long)
    if base == "real":
        return _Staged(name, lambda pa: pa.float32(), _as_float(single=True), unfit, too_long)
    if base == "date":
        return _Staged(name, lambda pa: pa.date32(), _as_date, unfit, too_long)
    if base == "datetime2":
        return _Staged(
            name, lambda pa: pa.timestamp("us"), _as_datetime(int(_params(staging_type)[0])), unfit, too_long
        )
    if base == "time":
        return _Staged(name, lambda pa: pa.time64("us"), _as_time(int(_params(staging_type)[0])), unfit, too_long)
    if base == "uniqueidentifier":
        return _Staged(name, lambda pa: pa.string(), _as_uuid, unfit, too_long)
    longest = _length(staging_type)
    return _Staged(
        name,
        (lambda pa: pa.large_binary()) if longest is None else (lambda pa: pa.binary()),
        _as_binary(longest),
        unfit,
        too_long,
    )


# A character outside the BMP: two UTF-16 units, where Arrow counts one character.
_ASTRAL = r"[\x{10000}-\x{10FFFF}]"


def _text_as_text(units: int | None) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        import pyarrow.compute as pc

        if units is not None:
            sizes = pc.utf8_length(column)
            # As _batches counts a record's: in UTF-16 units, only where the characters could pass.
            if (pc.max(sizes).as_py() or 0) * 2 > units:
                sizes = pc.add(sizes, pc.count_substring_regex(column, _ASTRAL))
                if pc.max(sizes).as_py() > units:
                    raise _TooLong
        return column

    return read


def _text_as_whole(low: int, high: int) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        import pyarrow as pa
        import pyarrow.compute as pc

        out = pc.cast(_in_form(column, _PG_WHOLE), pa.int64())
        ends = pc.min_max(out).as_py()
        if ends["min"] is not None and not (low <= ends["min"] and ends["max"] <= high):
            raise ValueError
        return out

    return read


def _text_as_bit(column: Any) -> Any:
    import pyarrow.compute as pc

    return pc.equal(_in_form(column, "^[tf]$"), "t")


def _text_as_decimal(precision: int, scale: int) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        import pyarrow as pa
        import pyarrow.compute as pc

        # Never rounded: _from_text takes only a numeric of no more digits than the column's.
        return pc.cast(_in_form(column, _PG_DECIMAL), pa.decimal128(precision, scale))

    return read


def _text_as_float(single: bool) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        import pyarrow as pa
        import pyarrow.compute as pc

        out = pc.cast(_in_form(column, _PG_FLOAT), pa.float64())
        if single:
            # By way of a double, as a record's float is one before Arrow makes it a real.
            out = pc.cast(out, pa.float32(), safe=False)
        if pc.any(pc.is_inf(out), min_count=0).as_py():
            raise ValueError
        return out

    return read


def _text_as_date(column: Any) -> Any:
    import pyarrow as pa
    import pyarrow.compute as pc

    return pc.cast(_in_form(column, _PG_DATE), pa.date32())


def _text_as_datetime(column: Any) -> Any:
    import pyarrow as pa
    import pyarrow.compute as pc

    return pc.cast(_in_form(column, _PG_DATETIME), pa.timestamp("us"))


def _text_as_time(column: Any) -> Any:
    import pyarrow as pa
    import pyarrow.compute as pc

    # Arrow reads no time of day from text: read as a time on a day, then the time alone.
    moments = pc.binary_join_element_wise("1970-01-01", _in_form(column, _PG_TIME), " ")
    return pc.cast(pc.cast(moments, pa.timestamp("us")), pa.time64("us"))


def _text_as_uuid(column: Any) -> Any:
    return _in_form(column, _PG_UUID)


def _hex_as_binary(form: str, lead: int, longest: int | None) -> Callable[[Any], Any]:
    # Bytes from their hex text, after `lead` characters that begin every value (PostgreSQL's \x):
    # the whole column read at once (arrow_hex.bytes_of), only once every value is in `form`.
    def read(column: Any) -> Any:
        import pyarrow.compute as pc

        digits = _in_form(column, form)
        out = bytes_of(pc.utf8_slice_codeunits(digits, lead) if lead else digits)
        if longest is not None and (pc.max(pc.binary_length(out)).as_py() or 0) > longest:
            raise _TooLong
        return out

    return read


def _text_as_instant(digits: int) -> Callable[[Any], Any]:
    # A timestamptz as _text writes a record's (exact_text of psycopg2's datetime): ISO 8601 with
    # a T, six fractional digits cut to the column's or none, and the offset with its minutes. A
    # value in no such form (psycopg2 hands it on as the server's text) is left as it is.
    stamp = r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)(\.\d{1,6})?([+-]\d\d(:\d\d){0,2})$"
    head = r"^(.{10}T.{8}"

    def read(column: Any) -> Any:
        import pyarrow.compute as pc

        out = pc.replace_substring_regex(column, stamp, r"\1T\2\3\4")
        out = pc.replace_substring_regex(out, head + r"\.\d+)([+-])", r"\1000000\2")
        if digits:
            out = pc.replace_substring_regex(out, head + rf"\.\d{{{digits}}})\d*([+-])", r"\1\2")
        else:
            out = pc.replace_substring_regex(out, head + r")\.\d+([+-])", r"\1\2")
        return pc.replace_substring_regex(out, head + r".*[+-]\d\d)$", r"\1:00")

    return read


# The forms a SQL Server writes a value in through the source's CONVERTs (AzureSqlSource._as_text):
# a whole number, a decimal and a date as PostgreSQL writes them, a float always with its exponent,
# a time with its type's digits, up to seven, and an offset after a space.
_MS_CLOCK = r"\d\d:\d\d:\d\d(\.\d{1,7})?"
_MS_TIME = f"^{_MS_CLOCK}$"
_MS_DATETIME = rf"^\d{{4}}-\d\d-\d\d {_MS_CLOCK}$"
_MS_INSTANT = rf"^\d{{4}}-\d\d-\d\d {_MS_CLOCK} [+-]\d\d:\d\d$"
_MS_BYTES = r"^([0-9a-fA-F]{2})*$"


def _cut_to(column: Any, whole: int, digits: int) -> Any:
    # A time's text of `whole` characters before its fraction, cut to `digits` fractional digits,
    # never rounded, as a record's value is (_cut).
    import pyarrow.compute as pc

    return pc.utf8_slice_codeunits(column, 0, whole + 1 + digits if digits else whole)


def _ms_as_bit(column: Any) -> Any:
    import pyarrow.compute as pc

    return pc.equal(_in_form(column, "^[01]$"), "1")


def _ms_as_datetime(digits: int) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        import pyarrow as pa
        import pyarrow.compute as pc

        return pc.cast(_cut_to(_in_form(column, _MS_DATETIME), 19, digits), pa.timestamp("us"))

    return read


def _ms_as_time(digits: int) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        return _text_as_time(_cut_to(_in_form(column, _MS_TIME), 8, digits))

    return read


def _ms_as_moment_text(digits: int, form: str) -> Callable[[Any], Any]:
    # A datetime2 or a datetimeoffset for a column staged as text, as _text writes a record's
    # (exact_text): ISO 8601 with a T, the fraction cut to the column's digits, the offset joined on.
    stamp = r"^(.{10}) (.{8})" + (rf"((\.\d{{1,{digits}}})\d*)?" if digits else r"((\.\d+))?") + r"( ([+-]\d\d:\d\d))?$"
    rewrite = r"\1T\2\4\6" if digits else r"\1T\2\6"

    def read(column: Any) -> Any:
        import pyarrow.compute as pc

        return pc.replace_substring_regex(_in_form(column, form), stamp, rewrite)

    return read


def _ms_as_time_text(digits: int) -> Callable[[Any], Any]:
    def read(column: Any) -> Any:
        return _cut_to(_in_form(column, _MS_TIME), 8, digits)

    return read


def _my_as_instant(digits: int) -> Callable[[Any], Any]:
    # A MySQL TIMESTAMP, which the source's session writes in UTC with no offset: said to be at
    # +00, as its record is, then as PostgreSQL's.
    read = _text_as_instant(digits)

    def said(column: Any) -> Any:
        import pyarrow.compute as pc

        return read(pc.binary_join_element_wise(column, "+00", ""))

    return said


def _from_text(source: str, staged: _Staged, staging_type: str, final_type: str, digits: int) -> _Staged:
    # `staged` with how each source's text fills it (`reads`), for a source column of this type:
    # only where the column then holds what `staged.convert` makes of the value that source's
    # driver reads. Any other pair of types leaves it without, and its read on records.
    t = parse(source)
    base, final = _base(staging_type), _base(final_type)
    postgres: Callable[[Any], Any] | None = None
    sqlserver: Callable[[Any], Any] | None = None
    # A MySQL server writes each of these as PostgreSQL does, but for the two set after them.
    mysql: Callable[[Any], Any] | None = None
    if staged.text:
        staged.plain = final in _TEXT
        if t.kind("text", "character varying", "character", "bpchar") and staged.plain:
            postgres = sqlserver = _text_as_text(staged.units)
        elif t.timestamp and t.zoned and final == "datetimeoffset":
            postgres = _text_as_instant(digits)
            sqlserver = _ms_as_moment_text(digits, _MS_INSTANT)
            mysql = _my_as_instant(digits)
        elif t.timestamp and not t.zoned and final == "datetime2":
            sqlserver = _ms_as_moment_text(digits, _MS_DATETIME)
        elif t.time and not t.zoned and final == "time":
            sqlserver = _ms_as_time_text(digits)
    elif t.integer and base in _INT_BOUNDS:
        postgres = sqlserver = _text_as_whole(*_INT_BOUNDS[base])
    elif t.named("boolean") and base == "bit":
        postgres, sqlserver = _text_as_bit, _ms_as_bit
    elif t.numeric and base == "decimal":
        declared, (precision, scale) = t.decimal, (int(x) for x in _params(staging_type))
        if declared is not None and 0 <= declared[1] <= scale:
            postgres = sqlserver = _text_as_decimal(precision, scale)
    elif (t.named("double precision") and base == "float") or (t.named("real") and base == "real"):
        postgres = sqlserver = _text_as_float(single=base == "real")
    elif t.named("date") and base == "date":
        postgres = sqlserver = _text_as_date
    elif t.timestamp and not t.zoned and base == "datetime2":
        kept = int(_params(staging_type)[0])
        # A column that keeps fewer digits than its source cuts them: PostgreSQL's are left to
        # the record's cut, SQL Server's text is cut here as the record's value is.
        if cast(int, t.fraction) <= kept:
            postgres = _text_as_datetime
        sqlserver = _ms_as_datetime(kept)
    elif t.time and not t.zoned and base == "time":
        kept = int(_params(staging_type)[0])
        if cast(int, t.fraction) <= kept:
            postgres = _text_as_time
        sqlserver = _ms_as_time(kept)
    elif t.named("uuid") and base == "uniqueidentifier":
        postgres = sqlserver = _text_as_uuid
    elif t.named("bytea") and base == "varbinary":
        longest = _length(staging_type)
        postgres = _hex_as_binary(_PG_BYTES, 2, longest)
        sqlserver = mysql = _hex_as_binary(_MS_BYTES, 0, longest)
    if mysql is None and not (t.timestamp and t.zoned) and not t.named("bytea"):
        mysql = postgres
    staged.source = source
    staged.reads = {
        text: read
        for text, read in (("postgres", postgres), ("sqlserver", sqlserver), ("mysql", mysql))
        if read is not None
    }
    return staged


@dataclass
class _Stage:
    # None until read from the table: an instance that didn't make it (prepare_staging_table).
    columns: list[_Staged] | None = None
    seq: int = 0
    # About how many characters the next copy holds.
    chars: int = field(default_factory=lambda: _STAGE_CHARS)

    def fit(self, seconds: float | None, full: bool) -> None:
        # The next copy's size, by how long the last took: None for one whose connection dropped.
        # A copy that ended with its write, short of this size, says nothing for a larger one: its
        # time is its sign-in's.
        if seconds is None or seconds > _SLOW_COPY_SECONDS:
            self.chars = max(self.chars // 2, min(_LEAST_STAGE_CHARS, self.chars))
        elif full and seconds < _QUICK_COPY_SECONDS:
            self.chars = min(self.chars * 2, max(_MOST_STAGE_CHARS, self.chars))


# How a SQL step's text reads a parameter (#582): the session context key run_sql set, as its
# type. SESSION_CONTEXT answers a sql_variant, which converts only through its own type first.
_PARAMETER_TYPES = {
    ParameterType.TEXT: "nvarchar(4000)",
    ParameterType.INTEGER: "bigint",
    ParameterType.NUMBER: "decimal(38, 10)",
    ParameterType.DATE: "date",
    ParameterType.TIMESTAMP: "datetimeoffset",
    ParameterType.BOOLEAN: "bit",
}


def _read_parameter(number: int, kind: ParameterType) -> str:
    text = f"CAST(SESSION_CONTEXT(N'ferryman_p{number}') AS nvarchar(4000))"
    return text if kind == ParameterType.TEXT else f"CAST({text} AS {_PARAMETER_TYPES[kind]})"


def _null_parameter(kind: ParameterType) -> str:
    return f"CAST(NULL AS {_PARAMETER_TYPES[kind]})"


class AzureSqlDestination(WarehouseDestination):
    name = "azuresql"
    display_name = "SQL Server / Azure SQL"
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE]
    database_settings = {"server": None, "port": 1433, "database": None}
    names_ignore_case = True
    namespace_key = "schema"
    namespace_label = "Schema"
    default_namespace = "dbo"
    namespace_creatable = True
    max_name_chars = MAX_NAME_CHARS
    target_schema = {
        "type": "object",
        "properties": {
            "namespace": {
                "type": "string",
                "title": "Schema",
                "minLength": 1,
                "examples": ["sales"],
                "x-default-from": "source.namespace",
                "description": "Schema the table is written to. Defaults to the source's.",
            },
            "table": {
                "type": "string",
                "title": "Table",
                "minLength": 1,
                "examples": ["orders"],
                "x-default-from": "source.stream",
                "description": "Table the rows are written to. Defaults to the source table's name.",
            },
            "lock": {
                "type": "string",
                "title": "Lock",
                "enum": [AUTOMATIC_LOCK, TABLE_LOCK],
                "default": AUTOMATIC_LOCK,
                "x-enum-titles": {AUTOMATIC_LOCK: "Automatic", TABLE_LOCK: "Whole table"},
                "x-editable": True,
                "description": (
                    "Automatic leaves SQL Server to lock the rows each write touches, and to lock the table "
                    "itself once a write is large. Whole table (TABLOCK) locks the table from a run's first "
                    "write: nothing else can write it, or read it unless the database has read committed "
                    "snapshot on, until the run's write commits. Can be changed later."
                ),
            },
        },
        "additionalProperties": False,
    }
    # As AzureSqlSource: an Entra token names who signs in, so it replaces the user too.
    cloud_database = cloud.AZURE_SQL
    cloud_replaces = ("user", "password")
    cloud_needs = {
        cloud.AZURE: (
            "Encrypt yes, Trust server certificate no, a server ending in .database.windows.net, and "
            "a database user for the app: CREATE USER [app name] FROM EXTERNAL PROVIDER, with "
            "rights to create and change tables in the schema."
        ),
    }
    config_schema = connection_schema(
        database_example="warehouse",
        schema_description="Schema to write tables into. Defaults to dbo.",
    )

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        # mssql-python's connection, opened by the first write_staging: only bulk copies use it.
        self._bulk: Any = None
        self._config: dict = {}
        self._last_cursor: GuardedCursor | None = None
        # Set by cancel(): no bulk copy starts after it, since cancel reaches only a statement.
        self._canceled = False
        # Held by a cursor's close or cancel and by close(): see GuardedCursor.
        self._cursor_lock = threading.Lock()
        self._schema = "dbo"
        # The staging app locks this session holds, released on close.
        self._locks: set[str] = set()
        # The final table's own name of a column the source spells in another case (_columns).
        self._spelled: dict[str, str] = {}
        # Per staging table, its business columns and how many rows this run has staged in it.
        self._stages: defaultdict[str, _Stage] = defaultdict(_Stage)

    _quote = staticmethod(_qi)

    def _run_literal(self, run_id: uuid.UUID) -> str:
        return f"CONVERT(uniqueidentifier, '{run_id}')"

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # A numeric whose scale is past the decimal its type maps to (an unbounded one becomes
        # decimal(38,18)) is rounded there; a time keeps up to 7 fractional digits, all SQL
        # Server's own.
        out = []
        for name, src_type in columns.items():
            target = _target_type(src_type, key=name in key)
            source = parse(src_type)
            if source.numeric:
                declared = source.decimal
                if declared is None or declared[1] > int(_params(target)[1]):
                    out.append(data_loss(name, DataLossKind.NUMERIC_ROUNDED, src_type, target, name in key))
            elif _base(target) in _FRACTIONAL:
                given = source.fraction
                if given is not None and given > int(_params(target)[0]):
                    out.append(data_loss(name, DataLossKind.FRACTION_CUT, src_type, target, name in key))
        return out

    def connect(self, config: dict) -> None:
        # Not pinned to the checked address, as AzureSqlSource: Azure SQL refuses a login made to
        # an IP address.
        check_endpoint(config["server"], config.get("port", 1433), destination=True)
        self._schema = config.get("schema") or "dbo"
        self._named_schema = config.get("schema")
        self._config = config
        self._conn = open_connection(config, self.cloud_token)

    def access_checks(self) -> list[AccessCheck]:
        cur = self._cursor()
        try:
            return schema_access(cur, self._named_schema, create=True)
        finally:
            cur.close()

    def _cursor(self):
        # Every statement runs on the newest cursor, the one cancel() interrupts.
        self._last_cursor = GuardedCursor(self._conn.cursor(), self._cursor_lock)
        return self._last_cursor

    def _rows(self, sql: str, *params) -> list:
        cur = self._cursor()
        cur.execute(sql, *params)
        rows = cur.fetchall()
        cur.close()
        return rows

    def _run(self, sql: str, *params) -> int:
        cur = self._cursor()
        try:
            cur.execute(sql, *params)
        except self._pyodbc().Error as exc:
            # 1946: a row's key is longer than its index takes (900 bytes for the clustered primary
            # key Ferryman creates: two text key columns of 300 characters already are). Every
            # run would fail the same way, so it isn't retried.
            if "(1946)" in str(exc.args[-1]):
                raise PipelineConfigError(
                    "A row's primary key is longer than SQL Server's index on it allows (900 bytes "
                    "for the table's primary key). Shorten the key's values, or key the pipeline on "
                    "other columns."
                ) from None
            raise
        count = cur.rowcount
        cur.close()
        return count

    def list_namespaces(self) -> list[str]:
        # 16384 to 16399: the schemas of the fixed database roles, as the source leaves them out.
        return [
            name
            for (name,) in self._rows(
                "SELECT name FROM sys.schemas "
                "WHERE name NOT IN ('sys', 'INFORMATION_SCHEMA', 'guest') "
                "AND schema_id NOT BETWEEN 16384 AND 16399 ORDER BY name"
            )
        ]

    def describe_table(self, namespace: str, table: str) -> TableDescription | None:
        found = self._rows(
            "SELECT t.object_id, (SELECT SUM(p.rows) FROM sys.partitions p "
            "WHERE p.object_id = t.object_id AND p.index_id IN (0, 1)) "
            "FROM sys.tables t JOIN sys.schemas s ON s.schema_id = t.schema_id WHERE s.name = ? AND t.name = ?",
            namespace,
            table,
        )
        if not found:
            self._conn.rollback()
            return None
        object_id, count = found[0]
        columns = [
            CatalogColumn(name=name, type=_catalog_type(type_name, max_length, precision, scale), nullable=bool(null))
            for name, type_name, max_length, precision, scale, null in self._rows(
                # user_type_id names a CLR type (geography, geometry, hierarchyid), which share one
                # system_type_id that TYPE_NAME can't name.
                "SELECT name, TYPE_NAME(user_type_id), max_length, precision, scale, is_nullable "
                "FROM sys.columns WHERE object_id = ? ORDER BY column_id",
                object_id,
            )
        ]
        key = [
            name
            for (name,) in self._rows(
                "SELECT c.name FROM sys.indexes i "
                "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
                "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
                "WHERE i.object_id = ? AND i.is_primary_key = 1 ORDER BY ic.key_ordinal",
                object_id,
            )
        ]
        self._conn.rollback()
        # Its size needs VIEW DATABASE STATE, which a destination's login seldom has: left out.
        return TableDescription(
            columns=columns,
            key=key,
            rows=None if count is None else int(count),
        )

    def create_namespace(self, name: str) -> None:
        self._run(
            "IF SCHEMA_ID(?) IS NULL BEGIN DECLARE @sql nvarchar(300) = N'CREATE SCHEMA ' + QUOTENAME(?);"
            " EXEC(@sql) END",
            name,
            name,
        )
        self._conn.commit()

    def _locate(self, stream: str) -> tuple[str, str]:
        # A stream is a bare table name in the connection's schema; a dot is part of the name.
        return self._schema, stream

    def _ident(self, schema: str, table: str) -> str:
        return f"{_qi(schema)}.{_qi(table)}"

    def _staging(self, staging_table: str) -> str:
        return self._ident(self._schema, staging_table)

    def _lock_resource(self, staging_table: str) -> str:
        return f"ferryman:{self._schema}.{staging_table}"

    def _try_lock(self, resource: str) -> bool:
        (result,) = self._rows(
            "DECLARE @r int; EXEC @r = sp_getapplock @Resource = ?, @LockMode = 'Exclusive', "
            "@LockOwner = 'Session', @LockTimeout = 0; SELECT @r",
            resource,
        )[0]
        return result >= 0

    def _unlock(self, resource: str) -> None:
        self._run("EXEC sp_releaseapplock @Resource = ?, @LockOwner = 'Session'", resource)

    def _columns(self, schema: str, table: str, spelled: Iterable[str] = ()) -> dict[str, dict]:
        # Under `spelled`, the source's names: a column the table has in another case (Name for
        # name) is that column where the database ignores case, and goes by the source's spelling,
        # here and wherever else the catalog's names of this table are read (_spelled).
        rows = self._rows(
            # The system type, so an alias type compares as what it is made from; the CLR types
            # (geography, geometry, hierarchyid) share one system_type_id that TYPE_NAME can't
            # name, and with a NULL type for one every run failed on it (#258).
            "SELECT c.name, COALESCE(TYPE_NAME(c.system_type_id), TYPE_NAME(c.user_type_id)), "
            "c.max_length, c.precision, c.scale, c.is_nullable, c.collation_name, c.is_identity, "
            "CASE WHEN 'a' = 'A' COLLATE DATABASE_DEFAULT THEN 1 ELSE 0 END FROM sys.columns c "
            "WHERE c.object_id = OBJECT_ID(?) ORDER BY c.column_id",
            self._ident(schema, table),
        )
        by_case = {name.lower(): name for name in spelled} if rows and rows[0][8] else {}
        names = {row[0]: by_case.get(row[0].lower(), row[0]) for row in rows}
        if spelled:
            self._spelled = names
        return {
            names[name]: {
                "type": _format_type(type_name, max_length, precision, scale),
                "nullable": bool(nullable),
                "collation": collation,
                "identity": bool(identity),
            }
            for name, type_name, max_length, precision, scale, nullable, collation, identity, _ in rows
        }

    @contextmanager
    def _giving_identities(self, final: str, final_cols: dict, data_cols) -> Iterator[None]:
        # Around an insert into a table that numbers one of the copied columns by itself
        # (IDENTITY): the source's values are the rows', and SQL Server takes them only so.
        if not any(final_cols[c]["identity"] for c in data_cols):
            yield
            return
        self._run(f"SET IDENTITY_INSERT {final} ON")
        yield
        self._run(f"SET IDENTITY_INSERT {final} OFF")

    def _marks(self, schema: str, table: str) -> dict[str, str]:
        return {
            self._spelled.get(name, name): value
            for name, value in self._rows(
                "SELECT c.name, CAST(ep.value AS nvarchar(4000)) FROM sys.extended_properties ep "
                "JOIN sys.columns c ON c.object_id = ep.major_id AND c.column_id = ep.minor_id "
                "WHERE ep.class = 1 AND ep.name = ? AND ep.major_id = OBJECT_ID(?)",
                _MARK,
                self._ident(schema, table),
            )
        }

    def _set_mark(self, schema: str, table: str, column: str, value: str, existing: dict) -> None:
        proc = "sp_updateextendedproperty" if column in existing else "sp_addextendedproperty"
        self._run(
            f"EXEC {proc} @name = ?, @value = ?, @level0type = N'SCHEMA', @level0name = ?, "
            "@level1type = N'TABLE', @level1name = ?, @level2type = N'COLUMN', @level2name = ?",
            _MARK,
            value,
            schema,
            table,
            column,
        )
        existing[column] = value

    def _clear_marks(self, schema: str, table: str, columns) -> None:
        marks = self._marks(schema, table)
        for column in columns:
            if column in marks:
                self._run(
                    "EXEC sp_dropextendedproperty @name = ?, @level0type = N'SCHEMA', "
                    "@level0name = ?, @level1type = N'TABLE', @level1name = ?, "
                    "@level2type = N'COLUMN', @level2name = ?",
                    _MARK,
                    schema,
                    table,
                    column,
                )

    def _column_def(self, name: str, sqltype: str, nullable: bool, collation: str | None = None) -> str:
        collate = f" COLLATE {collation}" if collation and _base(sqltype) in _TEXT else ""
        return f"{_qi(name)} {sqltype}{collate} {'NULL' if nullable else 'NOT NULL'}"

    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
        type_change: TypeChangePolicy = TypeChangePolicy.STOP,
    ) -> SchemaChanges:
        # As the Postgres destination: a _dr_ column is staging's, and the curated two are
        # Ferryman's.
        for column in current_schema.columns:
            if column.startswith("_dr_"):
                raise PipelineConfigError(
                    f"source has a column named {column}; the _dr_ prefix is reserved for Ferryman's staging columns"
                )
        for curated in self.reserved_columns():
            if curated in current_schema.columns:
                raise PipelineConfigError(
                    f"source has a column named {curated}, which collides with a curated "
                    f"column Ferryman writes to the final table"
                )
        self._refuse_names_taken_for_one(current_schema.columns)
        schema, table = self._locate(stream)
        pk = primary_key_columns
        try:
            # Per pipeline, not per run, as on Postgres; the session's app lock lasts until
            # close(), covering write_staging and the merge.
            resource = self._lock_resource(staging_table)
            if resource not in self._locks:
                if not self._try_lock(resource):
                    self._conn.rollback()
                    raise RuntimeError(f"{self._schema}.{staging_table} is held by another run of this pipeline")
                self._locks.add(resource)
            self._run(f"DROP TABLE IF EXISTS {self._staging(staging_table)}")

            existing = self._columns(schema, table, current_schema.columns)
            if not existing:
                defs = []
                for name, src_type in current_schema.columns.items():
                    key = name in pk
                    defs.append(
                        self._column_def(
                            name,
                            _target_type(src_type, key=key),
                            nullable=not key and name not in current_schema.not_null,
                            collation=_KEY_COLLATION if key else None,
                        )
                    )
                defs.append(f"{_qi(_CURATED_TS)} datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET()")
                if _CURATED_DELETED in self.curated_columns:
                    defs.append(f"{_qi(_CURATED_DELETED)} datetimeoffset(6) NULL")
                defs += [f"{_qi(n)} {kind} NULL" for n, kind in _LINEAGE_TYPES.items() if n in self.curated_columns]
                if pk:
                    defs.append(f"PRIMARY KEY ({', '.join(_qi(c) for c in pk)})")
                self._run(f"CREATE TABLE {self._ident(schema, table)} ({', '.join(defs)})")
                changes = SchemaChanges()
            else:
                self._refuse_an_identity(f"{schema}.{table}", existing, current_schema.columns, pk)
                changes = self._reconcile(schema, table, current_schema, existing, pk, type_change)
            final_cols = self._columns(schema, table, current_schema.columns)
            # A business column is its final column's type in staging where a bulk copy carries that
            # type exactly, and text the merge converts where it doesn't (_is_typed): made after
            # the final table, whose columns say which.
            staging_defs = [self._staging_def(c, final_cols[c]) for c in current_schema.columns] + [
                "_dr_extracted_at datetimeoffset(6) NULL",
                "_dr_operation nvarchar(10) NULL",
                # The columns an event did not carry, as a JSON array; NULL when it is complete.
                "_dr_absent nvarchar(max) NULL",
                # The order the rows were staged in, counted here (write_staging): the newest row of
                # a key is the one staged last.
                "_dr_seq bigint NOT NULL",
            ]
            self._run(f"CREATE TABLE {self._staging(staging_table)} ({', '.join(staging_defs)})")
            self._conn.commit()
            self._stages[staging_table] = _Stage(
                [self._filled(c, kind, final_cols[c]) for c, kind in current_schema.columns.items()]
            )
            return changes
        except BaseException:
            self._conn.rollback()
            raise

    def _filled(self, name: str, source: str, final: dict) -> _Staged:
        staging_type, digits = _staging_type(final["type"]), self._kept_digits(final)
        return _from_text(
            source, _staged(name, staging_type, final["type"], digits), staging_type, final["type"], digits
        )

    def _staging_def(self, name: str, final: dict) -> str:
        # A typed column takes its final column's collation with its type: rows of one key are
        # told apart in staging as the final table tells them.
        collation = final["collation"] if _is_typed(final["type"]) else None
        return self._column_def(name, _staging_type(final["type"]), nullable=True, collation=collation)

    @staticmethod
    def _kept_digits(final: dict) -> int:
        # The fractional digits a time staged as text is cut to: its final column's, as CONVERT
        # would otherwise round them.
        return int(_params(final["type"])[0]) if _base(final["type"]) in _FRACTIONAL else 6

    def _reconcile(self, schema, table, source_schema, existing, pk, type_change) -> SchemaChanges:
        final = self._ident(schema, table)
        changes: list[dict] = []
        cut: list[dict] = []
        added: set[str] = set()
        if _CURATED_TS not in existing:
            self._run(f"ALTER TABLE {final} ADD {_qi(_CURATED_TS)} datetimeoffset(6) NULL")
        # Only for a pipeline that soft-deletes (#450), and the lineage columns it chose (#451),
        # NULL in the rows already there; one the table already has is kept.
        for name, kind in {_CURATED_DELETED: "datetimeoffset(6)", **_LINEAGE_TYPES}.items():
            if name in self.curated_columns and name in existing and name in _LINEAGE_TYPES:
                refuse_lineage_type(f"{schema}.{table}", name, existing[name]["type"], kind)
            if name in self.curated_columns and name not in existing:
                self._run(f"ALTER TABLE {final} ADD {_qi(name)} {kind} NULL")
        # Before the columns: SQL Server won't alter a column the old key still holds, and a
        # rebuild below commits, which must never fall between dropping the old key and making the
        # unique index on the new one.
        keyed = self._take_key(schema, table, source_schema, existing, pk)
        if keyed:
            changes += keyed
            added |= {c["column"] for c in keyed if c["change"] == SchemaChangeKind.ADDED.value}
            existing = self._columns(schema, table, source_schema.columns)

        for name, src_type in source_schema.columns.items():
            target = _target_type(src_type, key=name in pk)
            if name not in existing:
                self._run(f"ALTER TABLE {final} ADD {self._column_def(name, target, True)}")
                changes.append({"column": name, "change": SchemaChangeKind.ADDED.value, "to": target})
                added.add(name)
                continue
            current = existing[name]["type"]
            if name in pk and _base(current) in ("varchar", "char") and _base(target) in _TEXT:
                # An indexed key column can't be altered, so a code-page one is kept as it was
                # before #255: its values are checked as they are merged, for length in bytes
                # (_check_lengths) and for characters it can't store (_check_characters).
                continue
            target = _unicode_of(current, target)
            if current == target:
                continue
            fractional = _base(current) in _FRACTIONAL and _base(target) == _base(current)
            if name in pk and fractional and _is_widening(current, target):
                # A key column with fewer fractional digits than the source now sends (one written
                # before SQL Server's seventh digit was read, #264) can't be altered, and is kept:
                # its values are cut to its digits as they always were, and the run records the loss.
                cut.append(data_loss(name, DataLossKind.FRACTION_CUT, src_type, current, True))
                continue
            if _is_widening(current, target) and _keeps_values(current, target):
                if name in pk:
                    raise PipelineConfigError(
                        f"{schema}.{table}.{name} widened from {current} to {target} at the source, and "
                        f"SQL Server can't change a key column's type: drop the table's primary key, "
                        f"alter the column, add the key again, then run the pipeline again."
                    )
                info = existing[name]
                self._alter(
                    schema,
                    table,
                    name,
                    self._column_def(name, target, info["nullable"], info["collation"]),
                    f"widen it from {current} to {target}",
                )
                changes.append(
                    {"column": name, "change": SchemaChangeKind.WIDENED.value, "from": current, "to": target}
                )
            elif _is_widening(target, current):
                # The destination column already holds every value of the source's.
                pass
            else:
                changes.append(
                    self._rebuild(schema, table, name, existing, target, pk, type_change, set(source_schema.columns))
                )
                if changes[-1]["change"] == SchemaChangeKind.KEPT_AS.value:
                    added.add(name)

        # NOT NULL follows the source on columns in both, as on Postgres; ALTER COLUMN restates the
        # type and collation, which it would otherwise reset.
        now = self._columns(schema, table, source_schema.columns)
        for name in source_schema.columns:
            if name in pk or name not in existing or name in added:
                continue
            info = now[name]
            src_nn = name in source_schema.not_null
            if src_nn and info["nullable"]:
                if self._rows(f"SELECT TOP 1 1 FROM {final} WHERE {_qi(name)} IS NULL"):
                    # Rows not read since it was empty: nullable until a read fills them, as on
                    # Postgres.
                    continue
                self._alter(
                    schema,
                    table,
                    name,
                    self._column_def(name, info["type"], False, info["collation"]),
                    "make it NOT NULL, as at the source",
                )
                changes.append({"column": name, "change": SchemaChangeKind.NOT_NULL_SET.value})
            elif not src_nn and not info["nullable"]:
                self._alter(
                    schema,
                    table,
                    name,
                    self._column_def(name, info["type"], True, info["collation"]),
                    "let it hold NULL, as at the source",
                )
                changes.append({"column": name, "change": SchemaChangeKind.NOT_NULL_DROPPED.value})
        # A column the source no longer sends must accept NULL, or every insert fails on it; one the
        # table numbers by itself gets its value there, and can't.
        for name, info in now.items():
            # Ferryman's own two keep theirs; a lineage name may be a source column's (review of #453).
            if name in source_schema.columns or name in pk or name in ALWAYS_CURATED or info["nullable"]:
                continue
            if info["identity"]:
                continue
            self._alter(
                schema,
                table,
                name,
                self._column_def(name, info["type"], True, info["collation"]),
                "let it hold NULL now that the source no longer has it",
            )

        marks = self._marks(schema, table)
        refill = [c for c in source_schema.columns if (marks.get(c) or "").startswith(REFILLING)]
        columns_now = self._columns(schema, table, source_schema.columns)
        not_in_source = [
            c
            for c in columns_now
            if c not in source_schema.columns and c not in CURATED and not (marks.get(c) or "").startswith(KEPT)
        ]
        return SchemaChanges(
            changes=changes,
            refill=refill,
            not_in_source=not_in_source,
            data_loss=cut,
            not_written=self.not_written(columns_now, source_schema.columns),
        )

    def _alter(self, schema: str, table: str, name: str, definition: str, what: str) -> None:
        # ALTER COLUMN fails on a column an index, a constraint or a schema-bound view uses: a
        # configuration error to fix by hand, not a failure every retry repeats.
        try:
            self._run(f"ALTER TABLE {self._ident(schema, table)} ALTER COLUMN {definition}")
        except self._pyodbc().Error:
            raise PipelineConfigError(
                f"Couldn't change {schema}.{table}.{name} to {what}: an index, a constraint or a "
                f"schema-bound view uses the column. Change or drop it, then run the pipeline again."
            ) from None

    def _refuse_names_taken_for_one(self, columns: Iterable[str]) -> None:
        by_case: dict[str, list[str]] = {}
        for name in columns:
            by_case.setdefault(name.lower(), []).append(name)
        twice = [names for names in by_case.values() if len(names) > 1]
        if twice and self._rows("SELECT 1 WHERE 'a' = 'A' COLLATE DATABASE_DEFAULT"):
            raise PipelineConfigError(
                f"The source has columns whose names differ only in case ({', '.join(twice[0])}), and the "
                f"destination database's collation takes them for one name. Copy only one of them, or write to a "
                f"database whose collation tells case apart"
            )

    @staticmethod
    def _refuse_an_identity(place: str, final_cols: dict, copied: Iterable[str], pk: list[str]) -> None:
        for name in copied:
            if name in final_cols and final_cols[name]["identity"] and name not in pk:
                raise PipelineConfigError(
                    f"{place}.{name} is an identity column, which SQL Server never lets an update change, and it "
                    f"isn't part of the pipeline's key. Leave the column out of the pipeline, or make the table "
                    f"again without IDENTITY on it"
                )

    @staticmethod
    def _pyodbc():
        import pyodbc

        return pyodbc

    def _take_key(self, schema, table, source_schema, existing, pk) -> list[dict]:
        # The key changes as one unit, with no commit inside it: the old PRIMARY KEY goes, the key
        # columns take a key column's form, and the unique index on them is made. Done only while
        # no unique index holds the key, since a column an index holds can't be altered.
        changes: list[dict] = []
        replaced = self._replace_conflicting_key(schema, table, pk, source_schema)
        if replaced:
            changes.append(replaced)
        self._drop_stale_key_index(schema, table, pk)
        if not pk or self._has_unique_on(schema, table, pk):
            return changes
        final = self._ident(schema, table)
        for name in pk:
            if name not in source_schema.columns:
                continue
            target = _target_type(source_schema.columns[name], key=True)
            if name not in existing:
                self._run(f"ALTER TABLE {final} ADD {self._column_def(name, target, True, _KEY_COLLATION)}")
                changes.append({"column": name, "change": SchemaChangeKind.ADDED.value, "to": target})
                continue
            keyed = self._make_key_column(schema, table, name, existing[name], target)
            if keyed:
                changes.append(keyed)
        index = _unique_index_name(table)
        try:
            self._run(f"CREATE UNIQUE INDEX {_qi(index)} ON {final} ({', '.join(_qi(c) for c in pk)})")
        except self._pyodbc().IntegrityError:
            raise PipelineConfigError(
                f"Final table {schema}.{table} has duplicate primary keys; "
                f"cannot create the unique index required for MERGE/CDC"
            ) from None
        return changes

    def _make_key_column(self, schema, table, name, info, target) -> dict | None:
        # A column that joins the key after the table was made has a key column's form only by
        # chance: unbounded text or binary (nvarchar(max), varbinary(max)) can't be indexed, so
        # making the unique index on the key failed, a plain error retried until retries ran out,
        # and text compared ignoring case, where a key must not (_KEY_COLLATION). It takes the form
        # a key column is made with, and the source's type when that widens it, which it can't
        # once indexed. Unbounded text takes the widest key form, never the source's type: a
        # narrower one keeps the wider column, as anywhere, and nchar(n) would pad every value.
        # Any other change is refused here, as a rebuild refuses a key column, before the index
        # is made on a column that can't hold it. None: nothing changed; {}: only the collation.
        current = info["type"]
        text = _base(target) in _TEXT and _base(current) in _TEXT
        widens = _is_widening(current, target) and _keeps_values(current, target)
        if text and _length(current) is None:
            new_type = _KEY_TEXT
        elif target == _KEY_BINARY and current == "varbinary(max)":
            new_type = target
        elif current == target or _is_widening(target, current) or (text and not widens):
            new_type = current
        elif widens:
            new_type = target
        else:
            raise PipelineConfigError(
                f"Incompatible type change for {schema}.{table}.{name}: {current} -> {target}. "
                f"It is part of the primary key, which a rebuild never changes: change the "
                f"destination column yourself."
            )
        if new_type == current and (not text or info["collation"] == _KEY_COLLATION):
            return None
        if _length(current) is None and _base(current) in (*_TEXT, "varbinary"):
            # Narrowed to the key's length. DATALENGTH counts the stored bytes: two per UTF-16 unit
            # in nvarchar, one per character in varchar.
            limit = _length(new_type)
            most = limit * 2 if _base(current) in ("nvarchar", "nchar") else limit
            if self._rows(f"SELECT TOP 1 1 FROM {self._ident(schema, table)} WHERE DATALENGTH({_qi(name)}) > {most}"):
                raise PipelineConfigError(
                    f"{schema}.{table}.{name} is now part of the key, and a key column holds at most {limit} "
                    f"{'characters' if text else 'bytes'}, but the table already has longer values in it. "
                    f"Shorten them, or choose another key, then run the pipeline again."
                )
            change = SchemaChangeKind.CONVERTED.value
        else:
            change = SchemaChangeKind.WIDENED.value
        self._alter(
            schema,
            table,
            name,
            self._column_def(name, new_type, info["nullable"], _KEY_COLLATION if text else info["collation"]),
            f"a key column ({new_type})",
        )
        return {"column": name, "change": change, "from": current, "to": new_type} if new_type != current else {}

    def _drop_stale_key_index(self, schema, table, pk) -> None:
        # As on Postgres: Ferryman's unique index from an earlier key keeps enforcing it, so one
        # on other columns than the key goes, and _take_key makes it again on the key unless
        # something else holds it. So does one under this name that can't hold the key (not
        # unique, filtered, or disabled), or making the key's index would fail on its name every run.
        # Index names are per table in SQL Server: one here under this name is Ferryman's. A
        # foreign key on it is checked first, as for the primary key.
        if not pk:
            return
        final = self._ident(schema, table)
        index = _unique_index_name(table)
        rows = self._rows(
            "SELECT i.index_id, c.name, i.is_unique, i.has_filter, i.is_disabled FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(?) AND i.name = ? AND ic.is_included_column = 0",
            final,
            index,
        )
        cols = [self._spelled.get(r[1], r[1]) for r in rows]
        if not rows or (sorted(cols) == sorted(pk) and rows[0][2] and not rows[0][3] and not rows[0][4]):
            return
        if self._rows(
            "SELECT TOP 1 1 FROM sys.foreign_keys WHERE referenced_object_id = OBJECT_ID(?) AND key_index_id = ?",
            final,
            rows[0][0],
        ):
            raise PipelineConfigError(
                f"{schema}.{table}'s index {index}, Ferryman's unique index on an earlier key "
                f"({', '.join(cols)}), rejects rows the pipeline's key ({', '.join(pk)}) allows, and "
                f"something depends on it (a foreign key), so Ferryman won't drop it. Drop or change it "
                f"yourself, then run the pipeline again."
            )
        self._run(f"DROP INDEX {_qi(index)} ON {final}")

    def _replace_conflicting_key(self, schema, table, pk, source_schema) -> dict | None:
        # As on Postgres (#133): a PRIMARY KEY from the pipeline's earlier key that can reject rows
        # the new key allows goes (its columns don't include all the key's, or one that left the key
        # must now take NULL), and _take_key makes the unique index on the new key. A foreign key
        # on it is checked first, never left to a failed ALTER mid-transaction.
        if not pk:
            return None
        final = self._ident(schema, table)
        rows = self._rows(
            "SELECT kc.name, c.name FROM sys.key_constraints kc "
            "JOIN sys.index_columns ic ON ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE kc.parent_object_id = OBJECT_ID(?) AND kc.type = 'PK' ORDER BY ic.key_ordinal",
            final,
        )
        if not rows:
            return None
        name = rows[0][0]
        old_cols = [self._spelled.get(r[1], r[1]) for r in rows]
        loosened = [
            c for c in old_cols if c not in pk and (c not in source_schema.columns or c not in source_schema.not_null)
        ]
        if set(pk) <= set(old_cols) and not loosened:
            return None
        if self._rows(
            "SELECT TOP 1 1 FROM sys.foreign_keys fk JOIN sys.key_constraints kc "
            "ON kc.parent_object_id = fk.referenced_object_id AND kc.unique_index_id = fk.key_index_id "
            "WHERE kc.parent_object_id = OBJECT_ID(?) AND kc.type = 'PK'",
            final,
        ):
            raise PipelineConfigError(
                f"{schema}.{table}'s primary key ({', '.join(old_cols)}) rejects rows the pipeline's key "
                f"({', '.join(pk)}) allows, and something depends on it (a foreign key), so Ferryman "
                f"won't drop it. Drop or change that primary key yourself, then run the pipeline again."
            )
        self._run(f"ALTER TABLE {final} DROP CONSTRAINT {_qi(name)}")
        return {
            "column": ", ".join(pk),
            "change": SchemaChangeKind.KEY_REPLACED.value,
            "from": ", ".join(old_cols),
            "to": ", ".join(pk),
        }

    def _has_unique_on(self, schema: str, table: str, pk: list[str]) -> bool:
        rows = self._rows(
            "SELECT i.index_id, c.name FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(?) AND i.is_unique = 1 AND ic.is_included_column = 0 "
            "AND i.has_filter = 0 AND i.is_disabled = 0",
            self._ident(schema, table),
        )
        by_index: dict = {}
        for index_id, name in rows:
            by_index.setdefault(index_id, set()).add(self._spelled.get(name, name))
        return set(pk) in by_index.values()

    def _rebuild(self, schema, table, name, existing, target, pk, type_change, incoming) -> dict:
        current = existing[name]["type"]
        refuse_rebuild(f"{schema}.{table}.{name}", current, target, type_change, name in pk)
        pyodbc = self._pyodbc()
        final = self._ident(schema, table)
        col = _qi(name)
        info = existing[name]
        # Converted in place only when no stored value changes: every value converts and back to
        # itself (1.50 into an int is 2, '007' is 7). A conversion SQL Server doesn't allow at all
        # (error 529), or an ALTER an index or a constraint refuses, is a keep, as is padding into
        # nchar. A failed ALTER COLUMN rolls back its whole transaction, savepoints and all, so
        # what came before is committed first and the attempt has a transaction of its own.
        if _keeps_values(current, target):
            self._conn.commit()
            try:
                changed = self._rows(
                    f"SELECT TOP 1 1 FROM {final} WHERE {col} IS NOT NULL AND "
                    f"(TRY_CONVERT({target}, {col}) IS NULL "
                    f"OR TRY_CONVERT({current}, TRY_CONVERT({target}, {col})) IS NULL "
                    f"OR TRY_CONVERT({current}, TRY_CONVERT({target}, {col})) <> {col})"
                )
                if not changed:
                    self._run(
                        f"ALTER TABLE {final} ALTER COLUMN "
                        f"{self._column_def(name, target, info['nullable'], info['collation'])}"
                    )
                    return {"column": name, "change": SchemaChangeKind.CONVERTED.value, "from": current, "to": target}
            except pyodbc.Error:
                self._conn.rollback()

        # Read now: a rebuild earlier in this run has taken a name `existing` doesn't have. And
        # never the name of a source column this run has yet to add.
        kept = _kept_name(name, set(self._columns(schema, table)) | incoming | set(CURATED))
        marks = self._marks(schema, table)
        try:
            self._run("EXEC sp_rename ?, ?, N'COLUMN'", f"{final}.{col}", kept)
        except pyodbc.Error:
            raise PipelineConfigError(
                f"Incompatible type change for {schema}.{table}.{name}: {current} -> {target}, "
                f"and an object depends on the column (a schema-bound view or a computed column). "
                f"Change it, then run the pipeline again."
            ) from None
        if name in marks:
            marks[kept] = marks.pop(name)
        self._set_mark(schema, table, kept, kept_mark(name, current, target), marks)
        self._run(f"ALTER TABLE {final} ADD {self._column_def(name, target, True)}")
        self._set_mark(schema, table, name, REFILLING_MARK, marks)
        return {
            "column": name,
            "change": SchemaChangeKind.KEPT_AS.value,
            "from": current,
            "to": target,
            "kept_as": kept,
        }

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        # Rows go as TDS bulk copies (mssql-python's bulkcopy_arrow), one for each Arrow batch
        # (_batches): each value as its staging column's type (_staged), refused here when it isn't
        # one, and each row with its own _dr_seq. A copy runs on a connection of the driver's own,
        # which commits it. A write that fails leaves none of its rows (_unstage).
        stage = self._stages[staging_table]
        before = stage.seq
        try:
            if stage.columns is None:
                # Told from the staging table alone, whose columns are the types they are filled
                # as; refused without the final column's type, which only prepare_staging_table knew.
                stage.columns = [
                    _staged(c, info["type"], None, 6)
                    for c, info in self._columns(self._schema, staging_table).items()
                    if not c.startswith("_dr_")
                ]
            # Nothing of this session's may hold the staging table while a copy locks it.
            self._conn.commit()
            copied = before
            for batch, full in self._batches(stage, records):
                self._copy(staging_table, stage, batch, full, copied)
                # By the batch's own rows, never stage.seq: that counts the rows held back for
                # the next batch too (_batches), which a copy sent again must still delete.
                copied += batch.num_rows
        except BaseException:
            self._conn.rollback()
            self._unstage(staging_table, stage, before)
            raise

    reads_text = frozenset({"postgres", "sqlserver", "mysql"})

    def _of_type(self, source_type: str) -> list[_Staged]:
        # The staging columns this instance made for source columns of this type: none before
        # prepare_staging_table, so nothing is then read from a batch.
        return [c for stage in self._stages.values() for c in stage.columns or [] if c.source == source_type]

    def reads_column(self, source_type: str, text: str) -> bool:
        # By the staging columns made, not the type alone: what a column of this source type is
        # filled as follows its final column, which an earlier run or another hand may have made.
        columns = self._of_type(source_type)
        return bool(columns) and all(text in c.reads for c in columns)

    def holds_as_text(self, source_type: str) -> bool:
        columns = self._of_type(source_type)
        return bool(columns) and all(c.plain for c in columns)

    def write_batch(self, staging_table: str, batch: Batch) -> None:
        # A batch of a source's text as write_staging stages its records: each column
        # read by Arrow into its staging column's type (_from_text), refused by column and type
        # where a value is none of it, then bulk copies of about a copy's size (_Stage.fit).
        if not batch.count:
            return
        stage = self._stages[staging_table]
        before = stage.seq
        try:
            self._conn.commit()
            rows = self._typed(stage, batch)
            stage.seq += batch.count
            start = 0
            while start < batch.count:
                # The size as the copy before left it (_Stage.fit). A tail under a quarter of a
                # copy goes with the copy before it (_TAIL_SHARE).
                size = max(1, batch.count * stage.chars // max(batch.rows.nbytes, 1))
                end = batch.count if batch.count - start - size < size / _TAIL_SHARE else start + size
                piece = rows.slice(start, end - start)
                self._copy(staging_table, stage, piece, end - start >= size, before + start)
                start = end
        except BaseException:
            self._conn.rollback()
            self._unstage(staging_table, stage, before)
            raise

    def _typed(self, stage: _Stage, batch: Batch) -> Any:
        import pyarrow as pa

        text = batch.rows.combine_chunks()
        arrays = []
        for column in cast(list[_Staged], stage.columns):
            read = column.reads.get(batch.text) or _text_as_text(column.units)
            values = text.column(column.name)
            try:
                made = read(values.chunk(0) if values.num_chunks else pa.array([], pa.string()))
                arrays.append(made.cast(column.arrow(pa)))
            except _TooLong:
                raise PipelineConfigError(column.too_long) from None
            except (pa.ArrowException, ValueError, TypeError):
                # Arrow's refusal quotes the value: the column's own is raised in its place.
                raise PipelineConfigError(column.unfit) from None
        count = batch.count
        arrays += [
            pa.repeat(pa.scalar(batch.extracted_at, pa.timestamp("us", tz="UTC")), count),
            pa.nulls(count, pa.string()),
            pa.nulls(count, pa.large_string()),
            pa.array(range(stage.seq + 1, stage.seq + count + 1), pa.int64()),
        ]
        return pa.record_batch(arrays, names=[f"c{i}" for i in range(len(arrays))])

    def _copy(self, staging_table: str, stage: _Stage, batch: Any, full: bool, copied: int) -> None:
        # One batch as one bulk copy. A connection that dropped under it (_DROPPED) says nothing
        # of whether its rows were committed, so they are taken out by their _dr_seq, all past
        # `copied`, and the batch is sent again, on the new connection every copy opens.
        if self._bulk is None:
            self._bulk = open_bulk_connection(self._config, self.cloud_token, self.renew_cloud_token)
        for attempt in range(1, _COPY_ATTEMPTS + 1):
            if self._canceled:
                raise RuntimeError("The write was canceled")
            cur = self._bulk.cursor()
            began = time_module.monotonic()
            try:
                cur.bulkcopy_arrow(
                    self._staging(staging_table),
                    batch,
                    timeout=_BULK_TIMEOUT_SECONDS,
                    # With no index on it, the lock that lets SQL Server log the copy minimally
                    # where the database's recovery model allows it.
                    table_lock=True,
                    keep_nulls=True,
                )
                stage.fit(time_module.monotonic() - began, full)
                return
            except RuntimeError as exc:
                if attempt == _COPY_ATTEMPTS or not str(exc).startswith(_DROPPED):
                    raise
                stage.fit(None, full)
                log.warning(
                    "The connection dropped under a bulk copy into %s (attempt %d of %d): sending it again",
                    staging_table,
                    attempt,
                    _COPY_ATTEMPTS,
                )
            finally:
                cur.close()
            self._run(f"DELETE FROM {self._staging(staging_table)} WHERE _dr_seq > {int(copied)}")
            self._conn.commit()

    def _unstage(self, staging_table: str, stage: _Stage, before: int) -> None:
        # The copies before the one that failed are committed, and this session's rollback doesn't
        # reach them: taken out by the count they carry. Best effort, on the way to raising the
        # write's own error.
        try:
            self._run(f"DELETE FROM {self._staging(staging_table)} WHERE _dr_seq > {int(before)}")
            self._conn.commit()
            stage.seq = before
        except Exception:
            log.warning("Could not remove the rows of a failed write from %s", staging_table, exc_info=True)

    def _batches(self, stage: _Stage, records: Iterator[Record]) -> Iterator[tuple[Any, bool]]:
        # The records as Arrow batches in the staging table's column order, which the copy maps
        # by position, never by name: a column's name is the source's. Each with whether it
        # reached a copy's size (_Stage.fit). A batch that has is held until the rows after it
        # are no tail (_TAIL_SHARE), and takes them with it when the records end first.
        import pyarrow as pa

        staged = cast(list[_Staged], stage.columns)
        width = len(staged)
        wanted = {column.name for column in staged}
        places = [
            (i, column.name, column.convert, column.units if column.text else None) for i, column in enumerate(staged)
        ]
        types = [column.arrow(pa) for column in staged]
        types += [pa.timestamp("us", tz="UTC"), pa.string(), pa.large_string(), pa.int64()]
        names = [f"c{i}" for i in range(width + 4)]

        def batch(columns: list[list]) -> Any:
            arrays = []
            for i, (values, kind) in enumerate(zip(columns, types, strict=True)):
                try:
                    arrays.append(pa.array(values, kind))
                except (pa.ArrowException, ValueError, TypeError, OverflowError):
                    # Arrow's refusal quotes the value: the column's own is raised in its place.
                    if i < width:
                        raise PipelineConfigError(staged[i].unfit) from None
                    raise
            return pa.record_batch(arrays, names=names)

        columns: list[list] = [[] for _ in types]
        held = 0
        # How many rows the batch held when it reached a copy's size, and the size it then had.
        cut, cut_held = 0, 0
        for r in records:
            stage.seq += 1
            data = r.data
            i = 0
            try:
                for i, c, convert, units in places:
                    value = data.get(c)
                    if value is not None:
                        value = convert(value)
                        if units is None:
                            held += len(value) if isinstance(value, (str, bytes)) else 8
                        else:
                            size = len(value)
                            held += size
                            # Counted in UTF-16 units, as the column counts: a character outside the
                            # BMP is two.
                            if size * 2 > units and len(value.encode("utf-16-le")) > 2 * units:
                                raise _TooLong
                    columns[i].append(value)
            except _TooLong:
                raise PipelineConfigError(staged[i].too_long) from None
            except (ValueError, ArithmeticError, TypeError):
                raise PipelineConfigError(staged[i].unfit) from None
            # By membership, never by the record's size: it may carry a column staging doesn't have.
            absent = None if data.keys() >= wanted else json.dumps([c.name for c in staged if c.name not in data])
            columns[width].append(r.extracted_at)
            columns[width + 1].append(r.operation.value if r.operation is not None else None)
            columns[width + 2].append(absent)
            columns[width + 3].append(stage.seq)
            # A row of empty values still takes a slot in every column, and its absent list its length.
            held += width + 40 + (len(absent) if absent else 0)
            if not cut and held >= stage.chars:
                cut, cut_held = len(columns[width + 3]), held
            if cut and (held - cut_held) * _TAIL_SHARE >= stage.chars:
                yield batch([values[:cut] for values in columns]), True
                columns, held = [values[cut:] for values in columns], held - cut_held
                cut = 0
                if held >= stage.chars:
                    cut, cut_held = len(columns[width + 3]), held
        if columns[width + 3]:
            yield batch(columns), bool(cut)

    def _convert(self, expr: str, info: dict) -> str:
        # Into a varchar or char, the collation goes on the value before it is converted: the
        # conversion uses its input's code page, so given after, the value went through the
        # database's. A Greek key in a Latin1 database became another letter (N'\u03a9' to
        # 'O'), on another row's key, having passed _check_characters, which reads the
        # column's code page.
        if info.get("typed"):
            # Staged as the final column's type, with its collation: read as it is.
            return expr
        if info["collation"] and _base(info["type"]) in ("varchar", "char"):
            expr = f"{expr} COLLATE {info['collation']}"
        out = f"CONVERT({info['type']}, {expr}{_style(info['type'])})"
        if info["collation"]:
            out += f" COLLATE {info['collation']}"
        return out

    def _as_staged(self, schema: str, table: str, staging_table: str) -> tuple[dict, list[str]]:
        # The final table's columns, each marked `typed` when staging holds it as that very type
        # and collation (the merge then reads it as it is), and staging's business columns.
        staged = {c: info for c, info in self._columns(self._schema, staging_table).items() if not c.startswith("_dr_")}
        final_cols = self._columns(schema, table, staged)
        for c, info in staged.items():
            final = final_cols[c]
            final["typed"] = info["type"] == final["type"] and info["collation"] == final["collation"]
        return final_cols, list(staged)

    @contextmanager
    def _converting(self, staging: str, final_cols: dict, data_cols) -> Iterator[None]:
        # Around the statements that convert the columns still staged as text.
        self._check_lengths(staging, final_cols, data_cols)
        self._check_characters(staging, final_cols, data_cols)
        try:
            yield
        except (self._pyodbc().DataError, self._pyodbc().ProgrammingError):
            self._conn.rollback()
            # Named by column, never by SQL Server's message, which carries the value. A conversion
            # SQL Server can't make is a DataError or, for some types (NaN or an infinity into
            # float, error 8114), a ProgrammingError; anything no column's TRY_CONVERT explains is
            # raised as it came.
            for c in data_cols:
                if not final_cols[c]["typed"] and self._rows(
                    f"SELECT TOP 1 1 FROM {staging} WHERE {_qi(c)} IS NOT NULL AND "
                    f"TRY_CONVERT({final_cols[c]['type']}, {_qi(c)}{_style(final_cols[c]['type'])}) IS NULL"
                ):
                    raise PipelineConfigError(_unfit(c, final_cols[c]["type"])) from None
            raise

    def _latest(
        self, staging_table: str, final_cols: dict, data_cols, pk, where: str = "1 = 1", extra: str = ""
    ) -> None:
        # #dr_latest: one row per key, the newest by staging order, every column of the final
        # table's type and collation, so it compares with the final table's directly.
        staging = self._staging(staging_table)
        keys = ", ".join(self._convert(f"{_qi(c)}", final_cols[c]) for c in pk)
        values = ", ".join(f"{self._convert(f's.{_qi(c)}', final_cols[c])} AS {_qi(c)}" for c in data_cols)
        self._run("DROP TABLE IF EXISTS #dr_latest")
        with self._converting(staging, final_cols, data_cols):
            self._refuse_keys_taken_for_one(staging, final_cols, pk, where)
            self._run(
                f"SELECT {values}, s._dr_extracted_at AS _dr_ts, "
                f"s._dr_operation{extra} INTO #dr_latest FROM (SELECT *, ROW_NUMBER() OVER "
                f"(PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn FROM {staging} WHERE {where}) s "
                f"WHERE s._dr_rn = 1"
            )
        # A heap with no statistics on its key: against a final table just made, the insert that
        # follows took ten times as long for the plan SQL Server chose without one. Not clustered,
        # whose 900 bytes are fewer than the unique index a final table may be keyed by takes.
        self._run(f"CREATE UNIQUE INDEX dr_latest_key ON #dr_latest ({', '.join(_qi(c) for c in pk)})")

    def _staged_latest(self, staging_table: str, final_cols: dict, data_cols, pk) -> str:
        # Staging made the latest rows itself, where every key column is staged as its type: the
        # older rows of a key are deleted from it and it is indexed on the key, uniquely, after
        # the load, never before it. What the merge reads then is staging, with no copy of every
        # row in a temporary table. An index that can't be unique says some key was staged twice.
        staging = self._staging(staging_table)
        keys = ", ".join(_qi(c) for c in pk)
        index = f"CREATE UNIQUE INDEX dr_staged_key ON {staging} ({keys})"
        # DDL on a table of this run's own: nothing of the final table's is open yet.
        self._conn.commit()
        try:
            self._run(index)
        except self._pyodbc().Error as exc:
            self._conn.rollback()
            if "(1505)" not in str(exc.args[-1]):
                raise
            self._refuse_keys_taken_for_one(staging, final_cols, pk)
            self._run(
                f"DELETE s FROM (SELECT ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn "
                f"FROM {staging}) s WHERE s._dr_rn > 1"
            )
            self._run(index)
        self._conn.commit()
        values = ", ".join(f"{self._convert(f's.{_qi(c)}', final_cols[c])} AS {_qi(c)}" for c in data_cols)
        return f"(SELECT {values}, s._dr_extracted_at AS _dr_ts FROM {staging} s)"

    def _refuse_keys_taken_for_one(self, staging: str, final_cols: dict, pk, where: str = "1 = 1") -> None:
        # Two keys the source tells apart that the table takes for one: under a collation that
        # ignores case ('a' and 'A'), which an existing table's key column may have. One row would
        # silently take the other's place. Not keys apart only by spaces at their end, which SQL
        # Server ignores under any collation: the guide says those are one. Only keys whose newest
        # change leaves a row: a key changed to the other spelling arrives as a delete of the one
        # and an insert of the other, in that order. After the insert, the delete is of another
        # row, and would take the inserted one with it.
        text = [c for c in pk if _base(final_cols[c]["type"]) in _TEXT]
        if not text:
            return
        keys = {c: self._convert(_qi(c), final_cols[c]) for c in pk}
        whole = ", ".join([*keys.values(), *(f"CONVERT(varbinary(900), RTRIM({keys[c]}))" for c in text)])
        named = ", ".join(f"{expr} AS {_qi(c)}" for c, expr in keys.items())
        if self._rows(
            f"SELECT TOP 1 1 FROM (SELECT {named}, _dr_seq, "
            f"CASE WHEN _dr_operation = 'DELETE' THEN NULL ELSE _dr_seq END AS _dr_live, "
            f"ROW_NUMBER() OVER (PARTITION BY {whole} ORDER BY _dr_seq DESC) AS _dr_rn FROM {staging} WHERE {where}) k "
            f"WHERE _dr_rn = 1 GROUP BY {', '.join(_qi(c) for c in pk)} "
            f"HAVING COUNT(_dr_live) > 1 OR MAX(_dr_live) < MAX(_dr_seq)"
        ):
            raise PipelineConfigError(
                f"The source has two rows whose keys ({', '.join(pk)}) differ only in case or accents, "
                f"and the destination table's collation takes them for one key, so one of the rows would be lost. Give the table's key a collation that tells them apart ({_KEY_COLLATION} tells case apart), "
                f"or correct the rows at the source"
            )

    @staticmethod
    def _respelled(final_cols: dict, pk) -> list[str]:
        # The text key columns whose collation may take two spellings for one key: never our own
        # tables', which compare bytes.
        return [
            c
            for c in pk
            if _base(final_cols[c]["type"]) in _TEXT and "_BIN" not in (final_cols[c]["collation"] or "").upper()
        ]

    def _refuse_a_key_of_another_row(self, final, final_cols, pk, latest, seek, staging="", live="") -> None:
        # The same for a key staged alone, whose other spelling an earlier run wrote. With
        # `staging`, a spelling whose newest change there is its delete is gone: a key changed to
        # another case of itself is a delete of the one and an insert of the other. `live` leaves
        # out the table's rows marked deleted, whose key another row may take.
        text = self._respelled(final_cols, pk)
        if not text:
            return

        def spelled(expr: str) -> str:
            return f"CONVERT(varbinary(900), RTRIM({expr}))"

        named = ""
        if staging:
            same = [f"{self._convert(f's.{_qi(c)}', final_cols[c])} = f.{_qi(c)}" for c in pk]
            same += [f"{spelled(self._convert(f's.{_qi(c)}', final_cols[c]))} = {spelled(f'f.{_qi(c)}')}" for c in text]
            newest = f"SELECT TOP 1 s._dr_operation FROM {staging} s WHERE {' AND '.join(same)} ORDER BY s._dr_seq DESC"
            named = f" AND ISNULL(({newest}), '') <> 'DELETE'"
        apart = " OR ".join(f"{spelled(f'f.{_qi(c)}')} <> {spelled(f'l.{_qi(c)}')}" for c in text)
        if self._rows(
            f"SELECT TOP 1 1 FROM {latest} l JOIN {final} f{seek} ON {self._match(pk)} WHERE ({apart}){live}{named}"
        ):
            raise PipelineConfigError(
                f"The source has a row whose key ({', '.join(pk)}) differs only in case or accents from the key of a "
                f"row already in the destination table, whose collation takes them for one key, so the table's row "
                f"would be lost. Give the table's key a collation that tells them apart ({_KEY_COLLATION} tells case "
                f"apart). If it is one row whose key the source spells another way now, change the key in the table "
                f"to match"
            )

    @staticmethod
    def _hinted(*hints: str) -> str:
        given = [hint for hint in hints if hint]
        return f" WITH ({', '.join(given)})" if given else ""

    def _locking(self) -> str:
        # The hint every statement that writes the final table puts on it, where the pipeline
        # chose to lock the whole table (target_schema's `lock`): one lock taken by the write's
        # first statement and held to its commit, in place of the row locks SQL Server takes and
        # escalates itself on a large write. Measured no faster on a server with nothing else
        # running (2,000,000 rows): it is a choice about who else may use the table meanwhile.
        # Only on the table a statement writes, never where it only reads it, and never on
        # staging, whose bulk copy locks its table whatever is chosen.
        return "TABLOCK" if self.target_options.get("lock") == TABLE_LOCK else ""

    def _seeking(self, schema: str, table: str, staged: int) -> str:
        # The hint a statement puts on the final table where it looks up the staged keys. Left to
        # itself, SQL Server reads the whole table for each statement of a merge once the stage
        # passes a few thousand rows, and for the insert copies every row aside first: 200,000
        # rows into 10,000,000 spent 26 of 33 seconds so. Through the key's unique index, which
        # prepare_staging_table left on every keyed table, the insert took a ninth of the time;
        # measured faster up to half the table staged, by less each step. The table's rows are
        # its catalog's count, never a COUNT(*). Only for a statement that reads the table for
        # the staged keys: one that looks for the rows the stage lacks reads it all anyway.
        (rows,) = self._rows(
            "SELECT SUM(p.rows) FROM sys.partitions p WHERE p.object_id = OBJECT_ID(?) AND p.index_id IN (0, 1)",
            self._ident(schema, table),
        )[0]
        return "FORCESEEK" if rows and staged * _SEEK_SHARE <= rows else ""

    def _check_lengths(self, staging: str, final_cols: dict, data_cols) -> None:
        # CONVERT cuts text or binary longer than the column without a word: a key over 450
        # characters would become another row's key. Refused instead, naming the column.
        checks = []
        for c in data_cols:
            sqltype = final_cols[c]["type"]
            n = _length(sqltype)
            if n is None or final_cols[c].get("typed"):
                continue
            if _base(sqltype) in ("nvarchar", "nchar"):
                # Unbounded before the mark is added: a bounded staging column's own 4,000 would
                # cut the mark off a value that fills it, and LEN would then pass it.
                checks.append((c, n, f"LEN(CONVERT(nvarchar(max), {_qi(c)}) + N'x') - 1 > {n}"))
            elif _base(sqltype) in _TEXT:
                # A varchar's length is bytes in its collation's code page: under a double-byte
                # or UTF-8 one, a value of n characters can be longer, and CONVERT would cut it.
                collate = f" COLLATE {final_cols[c]['collation']}" if final_cols[c]["collation"] else ""
                checks.append((c, n, f"DATALENGTH(CONVERT(varchar(max), {_qi(c)}{collate})) > {n}"))
            elif _base(sqltype) in ("varbinary", "binary"):
                checks.append((c, n, f"(LEN({_qi(c)}) - 2) / 2 > {n}"))
        if not checks or not self._rows(
            f"SELECT TOP 1 1 FROM {staging} WHERE {' OR '.join(f'({cond})' for _, _, cond in checks)}"
        ):
            return
        for c, n, cond in checks:
            if self._rows(f"SELECT TOP 1 1 FROM {staging} WHERE {cond}"):
                unit = "characters" if _base(final_cols[c]["type"]) in ("nvarchar", "nchar") else "bytes"
                raise PipelineConfigError(f"A value of column {c} is longer than the destination column's {n} {unit}.")

    def _check_characters(self, staging: str, final_cols: dict, data_cols) -> None:
        # CONVERT into a code page stores a character it lacks as another letter or "?", without
        # a word (N'\u03a9' becomes 'O' under Latin1): in a key, onto another row's key. Refused
        # instead, naming the column. Only a key column is still varchar or char when it is
        # merged; any other was made nvarchar (_unicode_of).
        for c in data_cols:
            sqltype = final_cols[c]["type"]
            if _base(sqltype) not in ("varchar", "char") or final_cols[c].get("typed"):
                continue
            collate = f" COLLATE {final_cols[c]['collation']}" if final_cols[c]["collation"] else ""
            back = f"CONVERT(nvarchar(max), CONVERT(varchar(max), {_qi(c)}{collate}))"
            if self._rows(
                f"SELECT TOP 1 1 FROM {staging} WHERE {_qi(c)} IS NOT NULL "
                f"AND {back} COLLATE {_KEY_COLLATION} <> {_qi(c)} COLLATE {_KEY_COLLATION}"
            ):
                raise PipelineConfigError(
                    f"A value of column {c} has a character the destination column's type, {sqltype}, can't "
                    f"store. Change the column to nvarchar: drop the table's primary key or unique index on "
                    f"it, alter the column, add the key again, then run the pipeline again."
                )

    def _differs(self, final_cols: dict, values: dict, revives: bool) -> str | None:
        # When a matched row is rewritten: a value staged for it differs from the table's, or
        # (`revives`) the row is marked deleted and the write brings it back. A row read again
        # unchanged is left as it is, _extracted_at included. `values` maps each column to the
        # expression written to it, already of the column's type (#dr_latest). EXCEPT compares
        # NULLs as equal. Text is compared by its bytes: `=` follows the column's collation,
        # which by default ignores case, and ignores trailing spaces under any collation, so a
        # change of only those was never written. Types EXCEPT won't compare go the same way.
        # A datetimeoffset is compared with its offset: 03:00+00:00 and 04:00+01:00 are one
        # instant, equal to =, and two stored values.
        def stored(c: str, expr: str) -> str:
            base = _base(final_cols[c]["type"])
            if base == "datetimeoffset":
                return f"{expr}, DATEPART(tz, {expr})"
            if base in _TEXT or base == "image":
                return f"CONVERT(varbinary(max), {expr})"
            if base in ("xml", "text", "ntext"):
                return f"CONVERT(varbinary(max), CONVERT(nvarchar(max), {expr}))"
            return expr

        differs = []
        if values:
            mine = ", ".join(stored(c, f"f.{_qi(c)}") for c in values)
            theirs = ", ".join(stored(c, v) for c, v in values.items())
            differs.append(f"EXISTS (SELECT {mine} EXCEPT SELECT {theirs})")
        if revives:
            differs.append(f"f.{_qi(_CURATED_DELETED)} IS NOT NULL")
        return " OR ".join(differs) or None

    def _refill(self, final: str, refill, data_cols, pk, latest: str = "#dr_latest") -> int:
        clauses = self._refill_clauses(refill, data_cols, pk)
        if clauses is None:
            return 0
        sets, gaps = clauses
        locked = self._hinted(self._locking())
        return self._run(
            f"UPDATE f SET {sets} FROM {final} f{locked} JOIN {latest} l ON {self._match(pk)} WHERE {gaps}"
        )

    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
        refill: list[str] | None = None,
    ) -> WriteResult:
        schema, table = self._locate(stream)
        final = self._ident(schema, table)
        staging = self._staging(staging_table)
        pk = primary_key_columns
        try:
            final_cols, data_cols = self._as_staged(schema, table, staging_table)
            (staged,) = self._rows(f"SELECT COUNT_BIG(*) FROM {staging}")[0]
            # The empty-snapshot guard, as on Postgres.
            if staged == 0 and removes_rows(write_mode, delete_strategy):
                self._refuse_an_empty_snapshot(final, f"{schema}.{table}", soft=marks_rows(write_mode, delete_strategy))

            if all(final_cols[c]["typed"] for c in pk):
                latest = self._staged_latest(staging_table, final_cols, data_cols, pk)
            else:
                # A key column staged as text is one key only once converted: the latest rows are
                # made in a temporary table, as every merge once made them.
                self._latest(staging_table, final_cols, data_cols, pk)
                latest = "#dr_latest"
            # A REPLACE empties the table first: nothing is left to look up.
            sought = "" if write_mode == WriteMode.REPLACE else self._seeking(schema, table, staged)
            seek, locked = self._hinted(sought), self._hinted(self._locking())
            written = self._hinted(sought, self._locking())
            # The temporary table's rows are converted already.
            with nullcontext() if latest == "#dr_latest" else self._converting(staging, final_cols, data_cols):
                deleted = 0
                if write_mode == WriteMode.REPLACE:
                    deleted = self._truncate_counted(final)
                elif not removes_rows(write_mode, delete_strategy):
                    # A write that removes rows has every row of the source: the table's other
                    # spelling is of a row that is gone.
                    self._refuse_a_key_of_another_row(final, final_cols, pk, latest, seek)
                updated = 0
                if write_mode == WriteMode.MERGE:
                    # The key too where another spelling matches it, or the row keeps the old one.
                    written_cols = [c for c in data_cols if c not in pk] + self._respelled(final_cols, pk)
                    sets = [f"{_qi(c)} = l.{_qi(c)}" for c in written_cols]
                    sets.append(f"{_qi(_CURATED_TS)} = l._dr_ts")
                    sets += [f"{_qi(n)} = {v}" for n, v, rewritten in self._lineage() if rewritten]
                    if delete_strategy == DeleteStrategy.SOFT_DELETE:
                        # A key in this snapshot is live again.
                        sets.append(f"{_qi(_CURATED_DELETED)} = NULL")
                    differs = self._differs(
                        final_cols,
                        {c: f"l.{_qi(c)}" for c in written_cols},
                        revives=delete_strategy == DeleteStrategy.SOFT_DELETE,
                    )
                    if differs:
                        updated = self._run(
                            f"UPDATE f SET {', '.join(sets)} FROM {final} f{written} JOIN {latest} l "
                            f"ON {self._match(pk)} WHERE {differs}"
                        )
                cols = ", ".join(_qi(c) for c in data_cols)
                # APPEND and REPLACE insert only keys the table lacks; MERGE updated the rest above.
                extra_cols, extra_values = self._lineage_insert()
                with self._giving_identities(final, final_cols, data_cols):
                    inserted = self._run(
                        f"INSERT INTO {final}{locked} ({cols}, {_qi(_CURATED_TS)}{extra_cols}) "
                        f"SELECT {', '.join(f'l.{_qi(c)}' for c in data_cols)}, l._dr_ts{extra_values} FROM {latest} l "
                        f"WHERE NOT EXISTS (SELECT 1 FROM {final} f{seek} WHERE {self._match(pk)})"
                    )
                if refill:
                    updated += self._refill(final, refill, data_cols, pk, latest)
                    self._clear_marks(schema, table, refill)
                if delete_strategy == DeleteStrategy.HARD_DELETE:
                    deleted += self._run(
                        f"DELETE f FROM {final} f{locked} "
                        f"WHERE NOT EXISTS (SELECT 1 FROM {latest} l WHERE {self._match(pk)})"
                    )
                elif delete_strategy == DeleteStrategy.SOFT_DELETE:
                    # Guarded on IS NULL, so a row keeps the time it was first seen missing.
                    deleted += self._run(
                        f"UPDATE f SET {_qi(_CURATED_DELETED)} = SYSDATETIMEOFFSET() FROM {final} f{locked} "
                        f"WHERE f.{_qi(_CURATED_DELETED)} IS NULL "
                        f"AND NOT EXISTS (SELECT 1 FROM {latest} l WHERE {self._match(pk)})"
                    )
            self._run("DROP TABLE IF EXISTS #dr_latest")
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        return merged(staged, inserted, updated, deleted)

    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
        full_snapshot: bool = False,
        refill: list[str] | None = None,
    ) -> WriteResult:
        schema, table = self._locate(stream)
        final = self._ident(schema, table)
        staging = self._staging(staging_table)
        pk = primary_key_columns
        soft = delete_strategy == DeleteStrategy.SOFT_DELETE
        deleted_col = _qi(_CURATED_DELETED)
        try:
            final_cols, data_cols = self._as_staged(schema, table, staging_table)
            update_cols = [c for c in data_cols if c not in pk]
            if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A change read's snapshot that found no rows: refused, as on Postgres.
                (snapshot,) = self._rows(
                    f"SELECT COUNT_BIG(*) FROM {staging} "
                    f"WHERE _dr_operation IS NULL OR _dr_operation NOT IN ('DELETE', 'TRUNCATE')"
                )[0]
                if snapshot == 0:
                    self._refuse_an_empty_snapshot(final, f"{schema}.{table}", soft=soft)
            (staged,) = self._rows(f"SELECT COUNT_BIG(*) FROM {staging}")[0]
            # The rows a delete event removed or marked, of `deleted`.
            removed = 0
            deleted = 0
            truncated_at = None
            if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A source TRUNCATE empties the table at that point in the stream: clear the final
                # table and apply only what came after the last one (SOFT_DELETE marks instead,
                # below).
                (truncated_at,) = self._rows(f"SELECT MAX(_dr_seq) FROM {staging} WHERE _dr_operation = 'TRUNCATE'")[0]
                if truncated_at is not None and not soft:
                    deleted += self._truncate_counted(final)
            where = self._change_filter(delete_strategy, truncated_at)
            # A truncate that emptied the table left nothing to look up.
            sought = "" if truncated_at is not None and not soft else self._seeking(schema, table, staged)
            seek, locked = self._hinted(sought), self._hinted(self._locking())
            written = self._hinted(sought, self._locking())

            # A column some event left out takes the newest value an event in the batch sent for
            # that key, else the table's current value, as on Postgres.
            omitted = {
                c
                for (c,) in self._rows(
                    f"SELECT DISTINCT j.value FROM {staging} s CROSS APPLY OPENJSON(s._dr_absent) j "
                    f"WHERE s._dr_absent IS NOT NULL "
                    f"AND (s._dr_operation IS NULL OR s._dr_operation NOT IN ('DELETE', 'TRUNCATE'))"
                )
            } & set(update_cols)
            extra = ""
            sent_flags = {}
            for i, c in enumerate(sorted(omitted)):
                same_key = " AND ".join(
                    f"{self._convert(f's2.{_qi(k)}', final_cols[k])} = {self._convert(f's.{_qi(k)}', final_cols[k])}"
                    for k in pk
                )
                sent = (
                    f"(s2._dr_absent IS NULL OR NOT EXISTS "
                    f"(SELECT 1 FROM OPENJSON(s2._dr_absent) j WHERE j.value = N'{c.replace(chr(39), chr(39) * 2)}'))"
                )
                inner = f"FROM {staging} s2 WHERE {same_key} AND {where.replace('_dr_', 's2._dr_')} AND {sent}"
                flag = f"_dr_sent_{i}"
                sent_flags[c] = flag
                extra += (
                    f", (SELECT TOP 1 {self._convert(f's2.{_qi(c)}', final_cols[c])} {inner} "
                    f"ORDER BY s2._dr_seq DESC) AS {_qi(f'_dr_value_{i}')}"
                    f", CASE WHEN EXISTS (SELECT 1 {inner}) THEN 1 ELSE 0 END AS {flag}"
                )
            self._latest(staging_table, final_cols, data_cols, pk, where, extra)
            removes = delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE)
            if not (removes and (full_snapshot or truncated_at is not None)):
                live_rows = f" AND f.{deleted_col} IS NULL" if soft else ""
                self._refuse_a_key_of_another_row(final, final_cols, pk, "#dr_latest", seek, staging, live_rows)
            written_cols = update_cols + self._respelled(final_cols, pk)

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                removed = self._run(
                    f"DELETE f FROM {final} f{written} WHERE EXISTS (SELECT 1 FROM #dr_latest l "
                    f"WHERE l._dr_operation = 'DELETE' AND {self._match(pk)})"
                )
            elif soft:
                # A key the table doesn't have is left alone, as on Postgres.
                removed = self._run(
                    f"UPDATE f SET {deleted_col} = SYSDATETIMEOFFSET() FROM {final} f{written} "
                    f"WHERE f.{deleted_col} IS NULL AND EXISTS (SELECT 1 FROM #dr_latest l "
                    f"WHERE l._dr_operation = 'DELETE' AND {self._match(pk)})"
                )
            deleted += removed

            def value(c: str, current: str) -> str:
                if c not in sent_flags:
                    return f"l.{_qi(c)}"
                i = sorted(omitted).index(c)
                return f"CASE WHEN l.{sent_flags[c]} = 1 THEN l.{_qi(f'_dr_value_{i}')} ELSE {current} END"

            live = "(l._dr_operation IS NULL OR l._dr_operation <> 'DELETE')"
            sets = [f"{_qi(c)} = {value(c, f'f.{_qi(c)}')}" for c in written_cols]
            sets.append(f"{_qi(_CURATED_TS)} = l._dr_ts")
            sets += [f"{_qi(n)} = {v}" for n, v, rewritten in self._lineage() if rewritten]
            if soft:
                # A key inserted or updated after its delete is live again.
                sets.append(f"{deleted_col} = NULL")
            # A change that leaves the row as the table has it (a replayed batch, an update to a
            # column not copied) writes nothing.
            differs = self._differs(
                final_cols,
                {c: value(c, f"f.{_qi(c)}") for c in written_cols},
                revives=soft,
            )
            updated = (
                self._run(
                    f"UPDATE f SET {', '.join(sets)} FROM {final} f{written} JOIN #dr_latest l "
                    f"ON {self._match(pk)} WHERE {live} AND ({differs})"
                )
                if differs
                else 0
            )
            cols = ", ".join(_qi(c) for c in data_cols)
            extra_cols, extra_values = self._lineage_insert()
            with self._giving_identities(final, final_cols, data_cols):
                inserted = self._run(
                    f"INSERT INTO {final}{locked} ({cols}, {_qi(_CURATED_TS)}{extra_cols}) "
                    f"SELECT {', '.join(value(c, 'NULL') for c in data_cols)}, l._dr_ts{extra_values} FROM #dr_latest l "
                    f"WHERE {live} AND NOT EXISTS (SELECT 1 FROM {final} f{seek} WHERE {self._match(pk)})"
                )
            if soft and truncated_at is not None:
                # SOFT_DELETE's truncate: every live row no change after it touched. Marked after
                # them, so a key they bring back is never counted as deleted.
                deleted += self._run(
                    f"UPDATE f SET {deleted_col} = SYSDATETIMEOFFSET() FROM {final} f{locked} "
                    f"WHERE f.{deleted_col} IS NULL AND NOT EXISTS (SELECT 1 FROM #dr_latest l WHERE {self._match(pk)})"
                )
            # Staging holds the whole table (a snapshot) plus every change since, so a key absent
            # from it was deleted before the snapshot.
            if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                keys = ", ".join(f"{self._convert(_qi(c), final_cols[c])} AS {_qi(c)}" for c in pk)
                self._run("DROP TABLE IF EXISTS #dr_keys")
                self._run(
                    f"SELECT DISTINCT {keys} INTO #dr_keys FROM {staging} "
                    f"WHERE _dr_operation IS NULL OR _dr_operation <> 'TRUNCATE'"
                )
                absent = f"NOT EXISTS (SELECT 1 FROM #dr_keys l WHERE {self._match(pk)})"
                deleted += self._run(
                    f"UPDATE f SET {deleted_col} = SYSDATETIMEOFFSET() FROM {final} f{locked} "
                    f"WHERE f.{deleted_col} IS NULL AND {absent}"
                    if soft
                    else f"DELETE f FROM {final} f{locked} WHERE {absent}"
                )
                self._run("DROP TABLE #dr_keys")
            # Only a snapshot has every row, so only a snapshot settles a rebuild.
            if full_snapshot and refill:
                updated += self._refill(final, refill, data_cols, pk)
                self._clear_marks(schema, table, refill)
            self._run("DROP TABLE #dr_latest")
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        return changes_applied(int(staged), inserted, updated, removed, deleted)

    def _refuse_an_empty_snapshot(self, final: str, place: str, soft: bool) -> None:
        # As on Postgres: only live rows count under SOFT_DELETE. The caller's except rolls back.
        live = f" WHERE {_qi(_CURATED_DELETED)} IS NULL" if soft else ""
        (existing,) = self._rows(f"SELECT COUNT_BIG(*) FROM {final}{live}")[0]
        refuse_empty_snapshot(existing, place)

    def _truncate_counted(self, final: str) -> int:
        (removed,) = self._rows(f"SELECT COUNT_BIG(*) FROM {final}")[0]
        self._run(f"TRUNCATE TABLE {final}")
        return removed

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        active = {pid.replace("-", "") for pid in active_pipeline_ids}
        try:
            names = [
                name
                for (name,) in self._rows(
                    "SELECT t.name FROM sys.tables t WHERE t.schema_id = SCHEMA_ID(?)", self._schema
                )
                if name.startswith(STAGING_PREFIX)
            ]
            # A live run holds its staging table's app lock until close; a DROP behind someone
            # else's lock gives up after 5s rather than hang this run.
            self._run("SET LOCK_TIMEOUT 5000")
            dropped = 0
            try:
                for name in names:
                    if name[len(STAGING_PREFIX) :] in active:
                        continue
                    resource = self._lock_resource(name)
                    if resource in self._locks or not self._try_lock(resource):
                        continue
                    try:
                        self._run(f"DROP TABLE IF EXISTS {self._staging(name)}")
                        self._conn.commit()
                    finally:
                        self._unlock(resource)
                    dropped += 1
            finally:
                self._run("SET LOCK_TIMEOUT -1")
            self._conn.commit()
            return dropped
        except BaseException:
            self._conn.rollback()
            raise

    def drop_final_table(self, stream: str) -> None:
        # Bounded as drop_staging_table is: behind a session with the table open, the drop waited
        # without limit, and every new reader of the table queued behind the drop.
        schema, table = self._locate(stream)
        try:
            self._run("SET LOCK_TIMEOUT 5000")
            try:
                self._run(f"DROP TABLE IF EXISTS {self._ident(schema, table)}")
            finally:
                self._run("SET LOCK_TIMEOUT -1")
            self._conn.commit()
        except self._pyodbc().Error as exc:
            self._conn.rollback()
            if "(1222)" in str(exc.args[-1]):
                raise RuntimeError("another session is using the table; try again when it has finished") from None
            raise
        except BaseException:
            self._conn.rollback()
            raise

    def drop_staging_table(self, staging_table: str) -> None:
        # Bounded, as on Postgres: a session reading the table fails the drop instead of hanging
        # the worker behind it.
        try:
            self._run("SET LOCK_TIMEOUT 5000")
            try:
                self._run(f"DROP TABLE IF EXISTS {self._staging(staging_table)}")
            finally:
                self._run("SET LOCK_TIMEOUT -1")
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    runs_sql = True

    def run_sql(self, sql: str, values: Mapping[str, Value] | None = None) -> int | None:
        # One batch, as the driver sends it (`GO` is a client's word, not T-SQL), in the
        # connection's transaction. Every result is read to its end: SQL Server reports an error
        # in a later statement only when its result is reached.
        # A parameter is a key of this session's context, read where the text named it: its value
        # is bound to sp_set_session_context, never put into the text.
        text, held = render(sql, values, _read_parameter, _null_parameter)
        pyodbc = self._pyodbc()
        cur = self._cursor()
        try:
            for number, value in enumerate(held):
                cur.execute("EXEC sp_set_session_context @key = ?, @value = ?", f"ferryman_p{number}", value)
            cur.execute(text)
            rows = cur.rowcount
            while cur.nextset():
                rows = cur.rowcount
            self._conn.commit()
        except (pyodbc.ProgrammingError, pyodbc.DataError, pyodbc.IntegrityError, pyodbc.NotSupportedError) as exc:
            self._conn.rollback()
            raise PipelineConfigError(_sql_error(exc)) from None
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            cur.close()
        return rows if rows >= 0 else None

    def cancel(self) -> None:
        # As AzureSqlSource.cancel: SQLCancel on the statement the run's thread is in. Its
        # transaction rolls back, so a merge stopped here leaves the final table as it was. A bulk
        # copy under way goes on to its end; no other starts (_copy).
        self._canceled = True
        cur = self._last_cursor
        if cur is not None:
            cur.cancel()

    def close(self) -> None:
        if self._conn is not None:
            # The session's app locks go with it; released first, best effort, so a run starting
            # right after finds them free.
            try:
                self._conn.rollback()
                for resource in self._locks:
                    self._unlock(resource)
                self._conn.commit()
            except Exception:
                log.warning("Could not release the staging locks before closing", exc_info=True)
            finally:
                self._locks.clear()
                with self._cursor_lock:
                    self._conn.close()
                self._conn = None
        if self._bulk is not None:
            try:
                self._bulk.close()
            except Exception:
                log.warning("Could not close the bulk copy connection", exc_info=True)
            finally:
                self._bulk = None
