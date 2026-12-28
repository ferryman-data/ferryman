import itertools
import json
import re
import uuid
from abc import abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import Path
from typing import Any, cast

from ferryman.connectors import local_staging, server_text
from ferryman.connectors.arrow_hex import bytes_of
from ferryman.connectors.base import (
    ALWAYS_CURATED,
    CURATED,
    FIRST_SEEN_AT,
    KEPT,
    REFILLING,
    REFILLING_MARK,
    RUN_ID,
    BaseDestination,
    CatalogColumn,
    SchemaChanges,
    SourceSchema,
    TableDescription,
    WriteResult,
    changes_applied,
    data_loss,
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
from ferryman.connectors.object_store import _DELTA_LOG, FileStore, _delta_reason, _store_failed
from ferryman.enums import DataLossKind, DeleteStrategy, SchemaChangeKind, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch, Record

# Where each run stages its rows: a local Delta table of its own, under the worker's temp
# directory (TMPDIR).
_STAGING_ROOT = "ferryman-staging"

_CURATED_TS = "_extracted_at"
_CURATED_DELETED = "_deleted_at"
# How many blob names the catalog lists in a container to find its Delta tables, as the Blob
# Storage source's folder picker does: a container can hold millions of files.

# A rebuild's markers, in the column's Delta metadata: committed with the rewrite that makes the
# column, so a run that dies after it still finds them. An empty value is no marker.
_MARK = "dataroute"

# A table is a folder: segments of letters, digits, '.', '_' and '-', none starting with '.'
# or '_' (which the Blob Storage source skips as hidden, and _delta_log among them). Anything
# wider would need percent-encoding in the table's URI, which delta-rs and readers apply
# differently.
_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)*")
_MAX_FOLDER = 1024

_WIDE = Context(prec=80)
_INT_RANK = {"int8": 0, "int16": 1, "int32": 2, "int64": 3}
_INT_DIGITS = {"int8": 3, "int16": 5, "int32": 10, "int64": 19}


def _lineage_types():
    # The lineage columns' types (#451): the run's uuid as text, and a time as _extracted_at's.
    import pyarrow as pa

    return {RUN_ID: pa.string(), FIRST_SEEN_AT: pa.timestamp("us", "UTC")}


def _q(name: str) -> str:
    # A DataFusion identifier: double-quoted, a " written twice.
    return '"' + name.replace('"', '""') + '"'


def _delta_type(pg_type: str):
    # The Delta (Arrow) type a source column, named in canonical Postgres types, is written as.
    # Anything without an equivalent is a string, and Delta strings have no length.
    import pyarrow as pa

    t = parse(pg_type)
    if t.array or t.json:
        return pa.string()
    if t.integer:
        return {"smallint": pa.int16(), "integer": pa.int32(), "bigint": pa.int64()}[t.name]
    if t.numeric:
        declared = t.decimal
        if declared is None:
            return pa.decimal128(38, 18)
        if declared[1] < 0:
            # Postgres rounds to tens or hundreds before the point: p - s digits, all whole.
            return pa.decimal128(min(declared[0] - declared[1], 38), 0)
        precision = max(1, min(declared[0], 38))
        return pa.decimal128(precision, min(declared[1], precision))
    if t.named("real"):
        return pa.float32()
    if t.named("double precision"):
        return pa.float64()
    if t.named("boolean"):
        return pa.bool_()
    if t.named("date"):
        return pa.date32()
    if t.timestamp:
        return pa.timestamp("us", "UTC") if t.zoned else pa.timestamp("us")
    if t.named("bytea"):
        return pa.binary()
    return pa.string()


def _type_name(t) -> str:
    # An Arrow type by its Delta name, as a run reports a change.
    import pyarrow as pa

    if pa.types.is_decimal(t):
        return f"decimal({t.precision},{t.scale})"
    if pa.types.is_timestamp(t):
        return "timestamp" if t.tz else "timestamp_ntz"
    names = {
        "int8": "byte",
        "int16": "short",
        "int32": "integer",
        "int64": "long",
        "float": "float",
        "double": "double",
        "bool": "boolean",
        "date32[day]": "date",
        "string": "string",
        "large_string": "string",
        "binary": "binary",
        "large_binary": "binary",
    }
    return names.get(str(t), str(t))


def _delta_type_name(t) -> str:
    # A column's type as the table's own Delta schema names it, nested types included (array<long>,
    # map<string,double>, struct<x:timestamp_ntz>), where the Arrow schema would say list<item: int64>.
    from deltalake.schema import ArrayType, MapType, StructType

    if isinstance(t, ArrayType):
        return f"array<{_delta_type_name(t.element_type)}>"
    if isinstance(t, MapType):
        return f"map<{_delta_type_name(t.key_type)},{_delta_type_name(t.value_type)}>"
    if isinstance(t, StructType):
        return "struct<" + ",".join(f"{f.name}:{_delta_type_name(f.type)}" for f in t.fields) + ">"
    return t.type


def _same(a, b) -> bool:
    # Delta reads a string back as large_string and binary as large_binary.
    import pyarrow as pa

    def norm(t):
        if pa.types.is_large_string(t) or pa.types.is_string_view(t):
            return pa.string()
        if pa.types.is_large_binary(t) or pa.types.is_binary_view(t):
            return pa.binary()
        return t

    return norm(a) == norm(b)


def _is_widening(current, target) -> bool:
    # target holds every value of current: the Postgres destination's rules, in Delta's types.
    import pyarrow as pa

    c, t = str(current), str(target)
    if c in _INT_RANK and t in _INT_RANK:
        return _INT_RANK[t] > _INT_RANK[c]
    if c in _INT_RANK and pa.types.is_decimal(target):
        return target.precision - target.scale >= _INT_DIGITS[c]
    if pa.types.is_decimal(current) and pa.types.is_decimal(target):
        return target.precision - target.scale >= current.precision - current.scale and target.scale >= current.scale
    return pa.types.is_float32(current) and pa.types.is_float64(target)


def _value(value, t):
    # A source value as the Python value pyarrow writes into a column of type t.
    import pyarrow as pa

    if value is None:
        return None
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, Decimal):
            return format(value, "f")
        if isinstance(value, (datetime, date, time)):
            # Six fractional digits at most, as always (a time, which Delta has no type for, is
            # a string): a key written so must stay that key, and seven would be another string.
            return value.isoformat()
        if isinstance(value, (list, dict)):
            return json.dumps(value, default=inside_json)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return "0x" + bytes(value).hex()
        return str(value)
    if pa.types.is_decimal(t):
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        # pyarrow refuses a value with more digits than the scale rather than rounding it. The
        # context's precision is wider than a decimal's 38 digits: the default 28 fails a value
        # that fits.
        return number.quantize(Decimal(1).scaleb(-t.scale), rounding=ROUND_HALF_UP, context=_WIDE)
    if pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return bytes(value)
    return value


# A PostgreSQL float's text: a number, or one of the three a float also holds, as the server
# writes them and as Arrow writes a file's (FolderSource).
_PG_FLOAT = f"^({server_text.PG_NUMBER}|NaN|nan|-?Infinity|-?inf)$"
_PG_INSTANT = (
    r"^(?P<at>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{1,6})?)"
    r"(?P<sign>[+-])(?P<hours>\d\d)(?::(?P<minutes>\d\d))?(?::(?P<seconds>\d\d))?$"
)
_PG_TIME_PART = r"^\d\d:\d\d:\d\d\.\d{1,6}$"


def _as_instant(column: Any) -> Any:
    # A timestamptz's text, in whatever zone the source's session wrote it, as the instant in UTC
    # pyarrow makes of psycopg2's datetime: its local time less its offset, an offset with seconds
    # included. Arrow's own parser reads no offset with seconds.

    return _instant(column, _PG_INSTANT)


def _instant(column: Any, form: str) -> Any:
    # A column in a form that names a local time (`at`, six fractional digits at most) and its
    # offset (`sign`, `hours`, and `minutes` and `seconds` where the form has them).
    import pyarrow as pa
    import pyarrow.compute as pc

    parts = pc.extract_regex(server_text.in_form(column, form), form)
    local = pc.struct_field(parts, "at").cast(pa.timestamp("us")).cast(pa.int64())
    offset = pc.multiply(pc.struct_field(parts, "hours").cast(pa.int64()), 3600)
    for part, seconds in (("minutes", 60), ("seconds", 1)):
        if f"(?P<{part}>" not in form:
            continue
        given = pc.struct_field(parts, part)
        given = pc.if_else(pc.equal(given, ""), "0", given).cast(pa.int64())
        offset = pc.add(offset, pc.multiply(given, seconds))
    offset = pc.multiply(offset, 1_000_000)
    east = pc.equal(pc.struct_field(parts, "sign"), "+")
    return pc.if_else(east, pc.subtract_checked(local, offset), pc.add_checked(local, offset)).cast(
        pa.timestamp("us", "UTC")
    )


def _as_iso_time(column: Any) -> Any:
    # A time's text as _value writes a record's (time.isoformat): six fractional digits where the
    # server wrote any, none where it wrote none. A value in no such form (24:00:00, which a
    # record carries as the server's text) is left as it is.
    import pyarrow.compute as pc

    padded = pc.utf8_slice_codeunits(pc.binary_join_element_wise(column, "00000", ""), 0, 15)
    return pc.if_else(pc.match_substring_regex(column, _PG_TIME_PART), padded, column)


def _from_postgres(source_type: str, t: Any) -> Callable[[Any], Any] | None:
    # How a column of this source type, as a PostgreSQL server's text, becomes the staging column
    # of Arrow type t holding what _value makes of the record's value: None where no reading does
    # (a numeric rounded to its decimal's scale, a time with a zone written as Python renders
    # it), which keeps the read on records. Each reads a whole column, only once all of
    # it is in the type's one form: a value outside it raises, as the record's value does.
    import pyarrow as pa
    import pyarrow.compute as pc

    s = parse(source_type)
    if s.array:
        return None
    if s.json and (pa.types.is_string(t) or pa.types.is_large_string(t)):
        # JSON is never decoded: a record carries the server's text of it, written as it is.
        return lambda column: column
    if s.integer and (pa.types.is_integer(t) or pa.types.is_decimal(t)):
        return lambda column: server_text.in_form(column, server_text.PG_WHOLE).cast(t)
    if s.numeric and pa.types.is_decimal(t):
        declared = s.decimal
        if declared is None or not 0 <= declared[1] <= t.scale:
            return None
        return lambda column: server_text.in_form(column, server_text.PG_DECIMAL).cast(t)
    if s.named("real", "double precision") and pa.types.is_floating(t):
        # Read as the double a record carries, then made the column's, as pyarrow makes a float's.
        return lambda column: server_text.in_form(column, _PG_FLOAT).cast(pa.float64()).cast(t, safe=False)
    if s.named("boolean") and pa.types.is_boolean(t):
        return lambda column: pc.equal(server_text.in_form(column, "^[tf]$"), "t")
    if s.named("date") and pa.types.is_date32(t):
        return lambda column: server_text.in_form(column, server_text.PG_DATE).cast(t)
    if s.timestamp and pa.types.is_timestamp(t) and bool(s.zoned) == bool(t.tz):
        if s.zoned:
            return _as_instant
        return lambda column: server_text.in_form(column, server_text.PG_DATETIME).cast(t)
    if s.named("bytea") and (pa.types.is_binary(t) or pa.types.is_large_binary(t)):
        return lambda column: bytes_of(
            pc.utf8_slice_codeunits(server_text.in_form(column, server_text.PG_BYTES), 2)
        ).cast(t)
    if s.time and not s.zoned and (pa.types.is_string(t) or pa.types.is_large_string(t)):
        return _as_iso_time
    return None


# SQL Server's text of each value (AzureSqlSource._as_text): a time with up to seven fractional
# digits, of which a record keeps six, cut and never rounded; an instant with its offset after a
# space; a bit as 1 or 0; bytes as bare hex.
_MS_CLOCK = r"\d\d:\d\d:\d\d(?:\.\d{1,7})?"
_MS_TIME = f"^{_MS_CLOCK}$"
_MS_DATETIME = rf"^\d{{4}}-\d\d-\d\d {_MS_CLOCK}$"
_MS_INSTANT = (
    r"^(?P<at>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d{1,6})?)\d? (?P<sign>[+-])(?P<hours>\d\d):(?P<minutes>\d\d)$"
)
_MS_BYTES = r"^([0-9a-fA-F]{2})*$"
_SEVENTH_DIGIT = r"(\.\d{6})\d$"


def _ms_as_iso_time(column: Any) -> Any:
    # A time as _value writes a record's (time.isoformat) of the value cut to microseconds: no
    # fraction where those six digits are zeros, all six otherwise.
    import pyarrow.compute as pc

    cut = pc.replace_substring_regex(server_text.in_form(column, _MS_TIME), _SEVENTH_DIGIT, r"\1")
    cut = pc.replace_substring_regex(cut, r"\.0+$", "")
    padded = pc.utf8_slice_codeunits(pc.binary_join_element_wise(cut, "00000", ""), 0, 15)
    return pc.if_else(pc.match_substring_regex(cut, _PG_TIME_PART), padded, cut)


def _from_sqlserver(source_type: str, t: Any) -> Callable[[Any], Any] | None:
    # As _from_postgres, for a column of a SQL Server's text: the forms the two servers share are
    # read as PostgreSQL's, the rest by SQL Server's own.
    import pyarrow as pa
    import pyarrow.compute as pc

    s = parse(source_type)
    if s.array or s.json:
        return None
    if s.named("boolean") and pa.types.is_boolean(t):
        return lambda column: pc.equal(server_text.in_form(column, "^[01]$"), "1")
    if s.named("real") and pa.types.is_floating(t):
        # The nine digits the server writes name one real: read as it, then made the column's.
        return lambda column: (
            server_text.in_form(column, server_text.PG_FLOAT).cast(pa.float64()).cast(pa.float32(), safe=False).cast(t)
        )
    if s.timestamp and pa.types.is_timestamp(t) and bool(s.zoned) == bool(t.tz):
        if s.zoned:
            return lambda column: _instant(column, _MS_INSTANT)
        return lambda column: pc.replace_substring_regex(
            server_text.in_form(column, _MS_DATETIME), _SEVENTH_DIGIT, r"\1"
        ).cast(t)
    if s.named("bytea") and (pa.types.is_binary(t) or pa.types.is_large_binary(t)):
        return lambda column: bytes_of(server_text.in_form(column, _MS_BYTES)).cast(t)
    if s.time and not s.zoned and (pa.types.is_string(t) or pa.types.is_large_string(t)):
        return _ms_as_iso_time
    if s.time or s.timestamp or s.named("bytea", "boolean", "real"):
        return None
    return _from_postgres(source_type, t)


def _from_mysql(source_type: str, t: Any) -> Callable[[Any], Any] | None:
    # As _from_postgres, for a column of a MySQL or MariaDB server's text, which writes each value
    # as PostgreSQL does but for two: a TIMESTAMP has no offset and is UTC, as the read's session
    # is, and bytes are bare hex.
    import pyarrow as pa

    s = parse(source_type)
    if s.timestamp and s.zoned:
        if not (pa.types.is_timestamp(t) and t.tz):
            return None
        return lambda column: (
            server_text.in_form(column, server_text.PG_DATETIME)
            .cast(pa.timestamp("us"))
            .cast(pa.int64())
            .cast(pa.timestamp("us", "UTC"))
        )
    if s.named("bytea"):
        if not (pa.types.is_binary(t) or pa.types.is_large_binary(t)):
            return None
        return lambda column: bytes_of(server_text.in_form(column, _MS_BYTES)).cast(t)
    if s.time and not s.zoned and (pa.types.is_string(t) or pa.types.is_large_string(t)):
        return _my_as_iso_time
    return _from_postgres(source_type, t)


def _my_as_iso_time(column: Any) -> Any:
    # A TIME's text as a record's value is written: a time of day by time.isoformat, a span
    # outside one (negative, or 24 hours and more) the same way, each with no fraction where it
    # is zero and six digits otherwise. The server writes every digit its column keeps.
    import pyarrow.compute as pc

    whole = pc.replace_substring_regex(column, r"^(-?\d{2,3}:\d\d:\d\d)\.0+$", r"\1")
    padded = pc.replace_substring_regex(pc.binary_join_element_wise(whole, "00000", ""), r"(\.\d{6})\d*$", r"\1")
    return pc.if_else(pc.match_substring_regex(whole, r"^-?\d{2,3}:\d\d:\d\d\.\d{1,6}$"), padded, whole)


_READERS = {"postgres": _from_postgres, "sqlserver": _from_sqlserver, "mysql": _from_mysql}


def _is_number(t) -> bool:
    import pyarrow as pa

    return pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t)


def _kept_name(column: str, taken: set[str], day: date | None = None) -> str:
    return kept_name(column, taken, day=day)


@contextmanager
def _writing(folder: str, store: str):
    # delta-rs's errors as a run's outcome. Another writer's commit first is a retry; any other
    # DeltaError is the table itself, which retrying doesn't change, unless the store failed
    # (_store_failed); an OSError is the connection or Storage's refusal. No message may carry the SAS (_delta_reason).
    from deltalake.exceptions import CommitFailedError, DeltaError

    try:
        yield
    except CommitFailedError as exc:
        raise RuntimeError(
            f"Another write to the Delta table {folder} committed first ({_delta_reason(exc)}); the run is tried again"
        ) from None
    except DeltaError as exc:
        if _store_failed(exc):
            raise ConnectionError(
                f"Could not reach the Delta table {folder} on {store}: {_delta_reason(exc)}"
            ) from None
        raise PipelineConfigError(f"Couldn't write the Delta table {folder}: {_delta_reason(exc)}") from None
    except OSError as exc:
        raise ConnectionError(f"Could not reach the Delta table {folder} on {store}: {_delta_reason(exc)}") from None


class _Feed:
    # Batches for delta-rs to consume. An exception raised inside them reaches Python again as
    # a DeltaError holding its traceback, so it is kept here and raised in its own right.
    def __init__(self, schema, batches):
        import pyarrow as pa

        self.failure: BaseException | None = None
        self.rows = 0

        def guarded():
            try:
                for batch in batches:
                    self.rows += batch.num_rows
                    yield batch
            except Exception as exc:
                self.failure = exc
                raise

        self.reader = pa.RecordBatchReader.from_batches(schema, guarded())

    @contextmanager
    def raising(self):
        try:
            yield
        except Exception:
            if self.failure is not None:
                raise self.failure from None
            raise


@dataclass
class _Stage:
    # A run's staging table: a local Delta table, typed as the final table's columns.
    path: Path
    columns: dict  # business column -> Arrow type
    sources: dict[str, str]  # business column -> the source's type for it
    lock: int  # an open file holding the directory's flock until the run lets it go
    seq: itertools.count = field(default_factory=lambda: itertools.count(1))


class DeltaDestination(BaseDestination):
    # A Delta table in a folder of an object store: everything but the store itself, which a
    # subclass connects to (connect(), setting _service and _container) and tells delta-rs how to
    # reach (_location). A subclass names the store in messages (store_name).
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [
        DeleteStrategy.IGNORE,
        DeleteStrategy.HARD_DELETE,
        DeleteStrategy.SOFT_DELETE,
    ]
    namespace_separator = "/"
    store_name: str

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._service: FileStore = cast(FileStore, None)  # set by connect()
        self._container: str | None = None
        self._stages: dict[str, _Stage] = {}
        self._canceled = False

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # A timestamp keeps microseconds, and so does a time, written as a string of six digits at
        # most (_value); a numeric whose scale is past its decimal's (an unbounded one becomes
        # decimal(38,18)) is rounded half away from zero.
        import pyarrow as pa

        out = []
        for name, src_type in columns.items():
            t = _delta_type(src_type)
            if pa.types.is_decimal(t):
                declared = parse(src_type).decimal
                if declared is None or declared[1] > t.scale:
                    out.append(data_loss(name, DataLossKind.NUMERIC_ROUNDED, src_type, _type_name(t), name in key))
            elif pa.types.is_timestamp(t) or pa.types.is_string(t):
                given = parse(src_type).fraction
                if given is not None and given > 6:
                    out.append(data_loss(name, DataLossKind.FRACTION_CUT, src_type, _type_name(t), name in key))
        return out

    def describe_table(self, namespace: str, table: str) -> TableDescription | None:
        found = self._catalog_table(namespace, table.strip("/"))
        if found is None:
            return None
        fields = found.schema().fields
        # A Delta table has no primary key: the pipeline's key is Ferryman's, not the table's.
        return TableDescription(
            columns=[CatalogColumn(name=f.name, type=_delta_type_name(f.type), nullable=f.nullable) for f in fields],
            key=[],
        )

    def _catalog_table(self, container: str, folder: str):
        from deltalake import DeltaTable
        from deltalake.exceptions import DeltaError, TableNotFoundError

        uri, options = self._location(folder, container)
        try:
            return DeltaTable(uri, storage_options=options, without_files=True)
        except TableNotFoundError:
            return None
        except DeltaError as exc:
            if _store_failed(exc):
                raise ConnectionError(
                    f"Could not reach the Delta table {folder} on {self.store_name}: {_delta_reason(exc)}"
                ) from None
            raise PipelineConfigError(f"Couldn't read the Delta table {folder}: {_delta_reason(exc)}") from None
        except OSError as exc:
            raise ConnectionError(
                f"Could not reach the Delta table {folder} on {self.store_name}: {_delta_reason(exc)}"
            ) from None

    # Where a table lives and how delta-rs signs in to it; the tests point it at an emulator. The
    # catalog names its container; a write takes the connection's.
    @abstractmethod
    def _location(self, folder: str, container: str | None = None) -> tuple[str, dict]: ...

    def _require_container(self) -> str:
        if not self._container:
            raise PipelineConfigError("Pick a container: the connection doesn't set one, and neither does the pipeline")
        return self._container

    @staticmethod
    def _folder(stream: str) -> str:
        folder = stream.strip("/")
        if len(folder) > _MAX_FOLDER or not _FOLDER.fullmatch(folder):
            raise PipelineConfigError(
                f"{stream!r} can't be a Delta table's folder: use letters, digits, '.', '_' and '-', each folder "
                f"starting with a letter or digit, separated by '/'"
            )
        return folder

    def _table(self, folder: str):
        from deltalake import DeltaTable
        from deltalake.exceptions import TableNotFoundError

        uri, options = self._location(folder)
        try:
            return DeltaTable(uri, storage_options=options)
        except TableNotFoundError:
            return None

    def _check_free(self, container: str, folder: str) -> None:
        # A new table goes only where nothing else is: not inside another Delta table (its
        # partition folders), and not into a folder of other files.
        parts = folder.split("/")
        for depth in range(len(parts)):
            above = "/".join(parts[:depth])
            if self._service.has_blobs(container, f"{above}/{_DELTA_LOG}" if above else _DELTA_LOG):
                where = f"the Delta table {above}" if above else "the Delta table at the top of the container"
                raise PipelineConfigError(f"{folder} is inside {where}: write to a folder of its own")
        if self._service.has_blobs(container, f"{folder}/"):
            raise PipelineConfigError(f"{folder} holds files that aren't a Delta table: write to an empty folder")

    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
        type_change: TypeChangePolicy = TypeChangePolicy.STOP,
    ) -> SchemaChanges:
        import pyarrow as pa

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
        folder = self._folder(stream)
        container = self._require_container()
        pk = primary_key_columns
        with _writing(folder, self.store_name):
            table = self._table(folder)
            if table is None:
                self._check_free(container, folder)
                fields = [
                    pa.field(name, _delta_type(t), nullable=name not in pk)
                    for name, t in current_schema.columns.items()
                ] + [pa.field(_CURATED_TS, pa.timestamp("us", "UTC"), nullable=False)]
                if _CURATED_DELETED in self.curated_columns:
                    fields.append(pa.field(_CURATED_DELETED, pa.timestamp("us", "UTC")))
                fields += [pa.field(n, t) for n, t in _lineage_types().items() if n in self.curated_columns]
                from deltalake import DeltaTable

                uri, options = self._location(folder)
                DeltaTable.create(uri, schema=pa.schema(fields), storage_options=options)
                changes = SchemaChanges()
                final = {f.name: f.type for f in fields}
            else:
                changes, final = self._reconcile(folder, table, current_schema, pk, type_change)
        self._stage(staging_table, {c: final[c] for c in current_schema.columns}, dict(current_schema.columns))
        return changes

    def _reconcile(self, folder, table, source_schema: SourceSchema, pk, type_change):
        import pyarrow as pa

        existing = list(pa.schema(table.schema().to_arrow()))
        by_name = {f.name: f for f in existing}
        for n, t in _lineage_types().items():
            if n in self.curated_columns and n in by_name:
                refuse_lineage_type(folder, n, _type_name(by_name[n].type), _type_name(t))
        for name in pk:
            if name not in by_name:
                raise PipelineConfigError(
                    f"{folder} has no column {name}, which is part of the pipeline's key: its rows have no value "
                    f"for it. Write to a new folder, or key the pipeline on the table's columns."
                )
        changes: list[dict] = []
        # The table's columns as they will be: (field, the current column its values come from,
        # cast to the field's type, or None for an empty one).
        plan = [(f, f.name) for f in existing]
        # The names a column kept aside may not take: every one the table has, or this run gives it.
        taken = {*by_name, *source_schema.columns, *CURATED}
        added = []
        rewrite = False
        for name, src_type in source_schema.columns.items():
            target = _delta_type(src_type)
            current = by_name.get(name)
            if current is None:
                added.append(pa.field(name, target))
                changes.append({"column": name, "change": SchemaChangeKind.ADDED.value, "to": _type_name(target)})
                continue
            if _same(current.type, target) or _is_widening(target, current.type):
                # The same, or a narrower source type: the wider column holds every value.
                continue
            if _is_widening(current.type, target):
                plan = [(f.with_type(target), src) if f.name == name else (f, src) for f, src in plan]
                rewrite = True
                changes.append(
                    {
                        "column": name,
                        "change": SchemaChangeKind.WIDENED.value,
                        "from": _type_name(current.type),
                        "to": _type_name(target),
                    }
                )
                continue
            change, plan, new = self._rebuild(folder, table, name, current, target, pk, type_change, plan, taken)
            changes.append(change)
            added += new
            rewrite = True

        # A table something else made (Spark, Databricks) has neither curated column. Added
        # here, as the other destinations add them, and nullable, for the rows it already has:
        # without them delta-rs dropped _extracted_at from a merge without a word, and
        # SOFT_DELETE failed on "No field named t._deleted_at" (#256). Not a schema change of
        # the source's, so not among `changes`. _deleted_at only for a pipeline that
        # soft-deletes (#450).
        stamp = pa.timestamp("us", "UTC")
        written = [_CURATED_TS] + ([_CURATED_DELETED] if _CURATED_DELETED in self.curated_columns else [])
        added += [pa.field(name, stamp) for name in written if name not in by_name]
        # The lineage columns it chose (#451), NULL in the rows already there.
        added += [pa.field(n, t) for n, t in _lineage_types().items() if n in self.curated_columns and n not in by_name]

        # Key columns are made NOT NULL and the rest nullable: one that left the key with an edit
        # takes empty values again, or a row without it fails the write (#133). A rewrite carries it
        # in its schema; otherwise only the table's metadata changes.
        # Ferryman's own two keep theirs; a lineage name may be a source column's (review of #453).
        loosen = {f.name for f, _ in plan if not f.nullable and f.name not in pk and f.name not in ALWAYS_CURATED}
        plan = [(f.with_nullable(True), src) if f.name in loosen else (f, src) for f, src in plan]
        if rewrite:
            self._rewrite(folder, table, [*plan, *((f, None) for f in added)])
        else:
            for name in sorted(loosen):
                table.alter.drop_column_not_null(name)
            if added:
                from deltalake import Field

                table.alter.add_columns([Field.from_arrow(f) for f in added])

        fields = [f for f, _ in plan] + added
        marks = {f.name: (f.metadata or {}).get(_MARK.encode(), b"").decode() for f in fields}
        refill = [c for c in source_schema.columns if marks.get(c, "").startswith(REFILLING)]
        not_in_source = [
            f.name
            for f in fields
            if f.name not in source_schema.columns
            and f.name not in CURATED
            and not marks.get(f.name, "").startswith(KEPT)
        ]
        not_written = self.not_written({f.name for f in fields}, source_schema.columns)
        return SchemaChanges(changes=changes, refill=refill, not_in_source=not_in_source, not_written=not_written), {
            f.name: f.type for f in fields
        }

    def _rebuild(self, folder, table, name, current, target, pk, type_change, plan, taken):
        import pyarrow as pa

        cur, new = _type_name(current.type), _type_name(target)
        refuse_rebuild(f"{folder}.{name}", cur, new, type_change, name in pk)
        if self._converts(table, name, current.type, target):
            plan = [(f.with_type(target), src) if f.name == name else (f, src) for f, src in plan]
            return {"column": name, "change": SchemaChangeKind.CONVERTED.value, "from": cur, "to": new}, plan, []
        kept = _kept_name(name, taken | {f.name for f, _ in plan})
        meta = {_MARK: kept_mark(name, cur, new)}
        plan = [(f.with_name(kept).with_metadata(meta), src) if f.name == name else (f, src) for f, src in plan]
        refilling = pa.field(name, target, metadata={_MARK: REFILLING_MARK})
        return (
            {"column": name, "change": SchemaChangeKind.KEPT_AS.value, "from": cur, "to": new, "kept_as": kept},
            plan,
            [refilling],
        )

    @staticmethod
    def _converts(table, name: str, current, target) -> bool:
        # Converted in place only when no stored value changes: every value converts and back to
        # itself (1.50 into an integer is 2, '007' is 7). A cast pyarrow refuses is a keep. So is a
        # date or time and a number, which pyarrow turns into each other as a count since 1970.
        import pyarrow as pa
        import pyarrow.compute as pc
        from deltalake import QueryBuilder

        if pa.types.is_temporal(current) != pa.types.is_temporal(target) and (
            _is_number(current) or _is_number(target)
        ):
            return False
        reader = QueryBuilder().register("f", table).execute(f"SELECT {_q(name)} FROM f WHERE {_q(name)} IS NOT NULL")
        for raw in reader:
            column = pa.record_batch(raw).column(0).cast(current)
            try:
                back = pc.cast(pc.cast(column, target, safe=True), current, safe=True)
            except (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError):
                return False
            if not pc.all(pc.equal(back, column)).as_py():
                return False
        return True

    def _rewrite(self, folder, table, plan) -> None:
        # One overwrite, in one commit, of the whole table in its new schema: delta-rs can't
        # change a column's type. The old files stay until a VACUUM.
        import pyarrow as pa
        from deltalake import QueryBuilder, write_deltalake

        schema = pa.schema([f for f, _ in plan])
        reader = QueryBuilder().register("f", table).execute("SELECT * FROM f")

        def batches():
            for raw in reader:
                batch = pa.record_batch(raw)
                arrays = [
                    pa.nulls(batch.num_rows, f.type) if src is None else batch.column(src).cast(f.type, safe=True)
                    for f, src in plan
                ]
                yield pa.RecordBatch.from_arrays(arrays, schema=schema)

        feed = _Feed(schema, batches())
        with feed.raising():
            write_deltalake(table, feed.reader, mode="overwrite", schema_mode="overwrite")

    def _stage(self, staging_table: str, columns: dict, sources: dict[str, str]) -> None:
        import pyarrow as pa
        from deltalake import DeltaTable

        self.drop_staging_table(staging_table)
        # Held until the run lets the directory go, and released by the kernel if the process
        # dies: the precise in-use test for another worker's cleanup on this host.
        path, lock = local_staging.take(_STAGING_ROOT, staging_table)
        schema = pa.schema(
            [pa.field(c, t) for c, t in columns.items()]
            + [
                pa.field("_dr_extracted_at", pa.timestamp("us", "UTC")),
                pa.field("_dr_operation", pa.string()),
                # The columns an event did not carry; NULL when it is complete.
                pa.field("_dr_absent", pa.list_(pa.string())),
                pa.field("_dr_seq", pa.int64()),
            ]
        )
        DeltaTable.create(str(path / "rows"), schema=schema)
        self._stages[staging_table] = _Stage(path=path, columns=columns, sources=sources, lock=lock)

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        import pyarrow as pa
        from deltalake import write_deltalake

        if self._canceled:
            raise RuntimeError("The write was canceled")
        stage = self._stages[staging_table]
        rows = list(records)
        if not rows:
            return
        arrays = {}
        for c, t in stage.columns.items():
            try:
                arrays[c] = pa.array([_value(r.data.get(c), t) for r in rows], type=t)
            except (pa.ArrowException, OverflowError, TypeError, ValueError, ArithmeticError):
                # Named by column, never by value.
                raise PipelineConfigError(
                    f"A value of column {c} doesn't fit the destination column's type, {_type_name(t)}."
                ) from None
        arrays["_dr_extracted_at"] = pa.array([r.extracted_at for r in rows], type=pa.timestamp("us", "UTC"))
        arrays["_dr_operation"] = pa.array(
            [r.operation.value if r.operation is not None else None for r in rows], type=pa.string()
        )
        arrays["_dr_absent"] = pa.array(
            [[c for c in stage.columns if c not in r.data] or None for r in rows], type=pa.list_(pa.string())
        )
        arrays["_dr_seq"] = pa.array([next(stage.seq) for _ in rows], type=pa.int64())
        write_deltalake(str(stage.path / "rows"), pa.table(arrays), mode="append")

    reads_text = frozenset(_READERS)

    def _of_type(self, source_type: str) -> list:
        # The Arrow types of the staging columns made for source columns of this type: none
        # before prepare_staging_table.
        return [
            stage.columns[name]
            for stage in self._stages.values()
            for name, kind in stage.sources.items()
            if kind == source_type
        ]

    def reads_column(self, source_type: str, text: str) -> bool:
        # By the staging columns made, not the type alone: a column follows the table's, which
        # an earlier run may have made wider.
        columns = self._of_type(source_type)
        read = _READERS.get(text)
        return read is not None and bool(columns) and all(read(source_type, t) for t in columns)

    def holds_as_text(self, source_type: str) -> bool:
        import pyarrow as pa

        columns = self._of_type(source_type)
        return bool(columns) and all(pa.types.is_string(t) or pa.types.is_large_string(t) for t in columns)

    def write_batch(self, staging_table: str, batch: Batch) -> None:
        # A batch of a server's text as write_staging stages its records: each column read by
        # Arrow into its staging column's type (_READERS, by whose text it is), a column held as text
        # written as it is, refused by column and type where a value is none of it.
        import pyarrow as pa
        from deltalake import write_deltalake

        if self._canceled:
            raise RuntimeError("The write was canceled")
        stage = self._stages[staging_table]
        if not batch.count:
            return
        arrays = {}
        for c, t in stage.columns.items():
            try:
                column = batch.rows.column(c)
                read = _READERS[cast(str, batch.text)](stage.sources[c], t)
                arrays[c] = (read(column) if read is not None else column).cast(t)
            except (pa.ArrowException, OverflowError, TypeError, ValueError, ArithmeticError):
                raise PipelineConfigError(
                    f"A value of column {c} doesn't fit the destination column's type, {_type_name(t)}."
                ) from None
        count = batch.count
        arrays["_dr_extracted_at"] = pa.repeat(pa.scalar(batch.extracted_at, pa.timestamp("us", "UTC")), count)
        arrays["_dr_operation"] = pa.nulls(count, pa.string())
        arrays["_dr_absent"] = pa.nulls(count, pa.list_(pa.string()))
        arrays["_dr_seq"] = pa.array(list(itertools.islice(stage.seq, count)), type=pa.int64())
        write_deltalake(str(stage.path / "rows"), pa.table(arrays), mode="append")

    def _query(self, staging_table: str, sql: str, final=None):
        from deltalake import DeltaTable, QueryBuilder

        builder = QueryBuilder().register("stg", DeltaTable(str(self._stages[staging_table].path / "rows")))
        if final is not None:
            builder = builder.register("final", final)
        return builder.execute(sql)

    def _scalar(self, staging_table: str, sql: str, final=None):
        import pyarrow as pa

        rows = pa.table(self._query(staging_table, sql, final)).to_pylist()
        return next(iter(rows[0].values())) if rows else None

    @staticmethod
    def _latest(columns, pk) -> str:
        # One row per key, the newest by staging order.
        keys = ", ".join(_q(c) for c in pk)
        return (
            f"SELECT {', '.join(_q(c) for c in columns)}, _dr_extracted_at, _dr_operation FROM "
            f"(SELECT *, ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn FROM stg) "
            f"WHERE _dr_rn = 1"
        )

    def _changed(
        self, staging_table: str, table, source: str, columns: list[str], pk, new: str, matched: str, gone: str | None
    ) -> int:
        # The rows of `source` (one a key, read as `s`) that the merge will write, kept in a local
        # table of the run's own beside its stage: one whose key the table lacks and `new` holds
        # for, and one `matched` holds for with some row of the table that has its key (`t`).
        # With `gone`, a row too for each key of the table's rows no source row has and `gone`
        # holds for: the key alone, `_dr_gone` set. One row a key, however many rows of the table
        # have that key (a table something else wrote): delta-rs refuses a merge in which two
        # source rows match one row. The merge is given only these. A matched row no clause
        # writes costs delta-rs a record batch of its own until the merge ends (its duplicate
        # match check, deltalake 1.6 and later): a full load of a million rows that changed ten
        # thousand held 990,000 of them, and was killed past 13 GB. Read into a table first, never
        # handed on as it is read: the merge would write the table this reads.
        from deltalake import write_deltalake

        on = self._on(pk)
        chosen = ", ".join(f"s.{c}" for c in columns)
        sql = (
            f"SELECT {chosen}, FALSE AS _dr_gone FROM ({source}) s "
            f"WHERE (({new}) AND NOT EXISTS (SELECT 1 FROM final t WHERE {on})) "
            f"OR EXISTS (SELECT 1 FROM final t WHERE {on} AND ({matched}))"
        )
        if gone is not None:
            keys = [_q(c) for c in pk]
            absent = ", ".join(f"t.{c}" if c in keys else "NULL" for c in columns)
            sql += (
                f" UNION ALL SELECT {absent}, TRUE FROM (SELECT DISTINCT {', '.join(f't.{c}' for c in keys)} "
                f"FROM final t WHERE ({gone}) AND NOT EXISTS (SELECT 1 FROM ({source}) s WHERE {on})) t"
            )
        path = str(self._stages[staging_table].path / "changes")
        write_deltalake(path, self._query(staging_table, sql, table), mode="overwrite")
        return self._changes(staging_table, "SELECT COUNT(*) AS n FROM chg").read_all().to_pylist()[0]["n"]

    def _changes(self, staging_table: str, sql: str = "SELECT * FROM chg"):
        import pyarrow as pa
        from deltalake import DeltaTable, QueryBuilder

        table = DeltaTable(str(self._stages[staging_table].path / "changes"))
        return pa.RecordBatchReader.from_stream(QueryBuilder().register("chg", table).execute(sql))

    @staticmethod
    def _loose_keys(table, pk) -> str | None:
        # The table's rows with no value in a key column, which no source row matches (`=`), so
        # no row of _changed's stands for them: only where a key column can hold NULL (one that
        # joined the key after the table was made).
        loose = [f.name for f in table.schema().fields if f.name in pk and f.nullable]
        return " OR ".join(f"(t.{_q(c)} IS NULL)" for c in loose) or None

    def _refuse_null_keys(self, staging_table: str, folder: str, pk) -> None:
        # As on Postgres: a key column that joined the key after the table was made stays
        # nullable, and the merge's t.k = s.k never matches NULL, so a row with no value in it was
        # inserted again on every run (#174). A key column the table made NOT NULL refuses such a
        # row, but delta-rs's message previewed the rows (#172). Both are refused here, naming the
        # column; the stage is local, so the check costs one local scan.
        import pyarrow as pa

        rows = pa.table(
            self._query(
                staging_table,
                f"SELECT {', '.join(f'({_q(c)} IS NULL) AS {_q(c)}' for c in pk)} FROM stg "
                f"WHERE ({' OR '.join(f'{_q(c)} IS NULL' for c in pk)}) "
                f"AND (_dr_operation IS DISTINCT FROM 'TRUNCATE') LIMIT 1",
            )
        ).to_pylist()
        if rows:
            empty = [c for c in pk if rows[0][c]]
            raise PipelineConfigError(
                f"A row has no value in {', '.join(empty)}, part of the pipeline's key, so it can't be told "
                f"apart from other rows in {folder}. Fill the key at the source, or choose other key "
                f"columns, then run the pipeline again."
            )

    @staticmethod
    def _on(pk) -> str:
        return " AND ".join(f"t.{_q(c)} = s.{_q(c)}" for c in pk)

    @staticmethod
    def _differs(values: dict, revives: bool) -> str | None:
        # When a matched row is rewritten: a value staged for it differs from the table's, or
        # (`revives`) the row is marked deleted and the write brings it back. A row read again
        # unchanged is left as it is, _extracted_at included, and a merge that changes no row
        # makes no commit (measured, deltalake 1.6.6). `values` maps each quoted column to the
        # expression written to it. None when nothing could differ (a table of only its key).
        differs = [f"(t.{c} IS DISTINCT FROM {v})" for c, v in values.items()]
        if revives:
            differs.append(f"(t.{_q(_CURATED_DELETED)} IS NOT NULL)")
        return " OR ".join(differs) or None

    def _marks(self, staging_table: str, table, source: str, pk, deletes: bool, absent: bool) -> int:
        # The rows a SOFT_DELETE merge will mark deleted, counted before it: Delta's metrics
        # count a marked row as updated, and no longer every matched row is. `deletes`: a
        # source row whose last change is a delete; `absent`: a row the source no longer has.
        on = self._on(pk)
        live = f"(t.{_q(_CURATED_DELETED)} IS NULL)"
        marks = 0
        if deletes:
            marks += self._scalar(
                staging_table,
                f"SELECT COUNT(*) AS n FROM final t JOIN ({source}) s ON {on} WHERE (s._dr_operation = 'DELETE') AND {live}",
                table,
            )
        if absent:
            marks += self._scalar(
                staging_table,
                f"SELECT COUNT(*) AS n FROM final t WHERE {live} AND NOT EXISTS (SELECT 1 FROM ({source}) s WHERE {on})",
                table,
            )
        return marks

    def _lineage(self) -> list[tuple[str, str, bool]]:
        # The lineage columns this pipeline writes (#451), each with what an insert gives it (from
        # the stage's `s`) and whether an update rewrites it: `_run_id` wherever `_extracted_at` is
        # written; `_first_seen_at` once, on insert, never again. The run id is the control plane's
        # uuid, checked as one before it is put in the condition.
        out = []
        if RUN_ID in self.curated_columns:
            run = "NULL" if self.run_id is None else f"'{uuid.UUID(self.run_id)}'"
            out.append((RUN_ID, run, True))
        if FIRST_SEEN_AT in self.curated_columns:
            out.append((FIRST_SEEN_AT, "s._dr_extracted_at", False))
        return out

    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
        refill: list[str] | None = None,
    ) -> WriteResult:
        folder = self._folder(stream)
        stage = self._stages[staging_table]
        pk = primary_key_columns
        data_cols = list(stage.columns)
        with _writing(folder, self.store_name):
            self._refuse_null_keys(staging_table, folder, pk)
            table = self._table(folder)
            staged = self._scalar(staging_table, "SELECT COUNT(*) AS n FROM stg")
            if staged == 0:
                if removes_rows(write_mode, delete_strategy):
                    self._refuse_an_empty_snapshot(
                        staging_table, table, folder, soft=marks_rows(write_mode, delete_strategy)
                    )
                return WriteResult(0, 0, 0, 0, 0)

            soft = write_mode == WriteMode.MERGE and delete_strategy == DeleteStrategy.SOFT_DELETE
            marked = (
                self._marks(staging_table, table, "SELECT * FROM stg", pk, deletes=False, absent=True) if soft else 0
            )
            latest = self._latest(data_cols, pk)
            keys = {_q(c) for c in pk}
            fill = [c for c in (refill or []) if c in data_cols and c not in pk]
            if write_mode == WriteMode.REPLACE:
                deleted = table.count()
                inserted = self._overwrite(table, self._query(staging_table, latest), data_cols)
                updated = 0
            else:
                values = {_q(c): f"s.{_q(c)}" for c in data_cols}
                values[_q(_CURATED_TS)] = "s._dr_extracted_at"
                lineage = self._lineage()
                values.update({_q(n): v for n, v, _ in lineage})
                updates, differs = {}, None
                if write_mode == WriteMode.MERGE:
                    differs = self._differs(
                        {_q(c): f"s.{_q(c)}" for c in data_cols if _q(c) not in keys},
                        revives=soft,
                    )
                    # `_first_seen_at` only on insert (#451).
                    once = {_q(n) for n, _, rewritten in lineage if not rewritten}
                    updates = {k: v for k, v in values.items() if k not in keys and k not in once}
                    if soft:
                        # A key present in this snapshot is live again.
                        updates[_q(_CURATED_DELETED)] = "NULL"
                elif fill:
                    # APPEND leaves an existing row alone; a rebuilt column is filled in it
                    # too, and only where it is NULL.
                    updates = {_q(c): f"COALESCE(t.{_q(c)}, s.{_q(c)})" for c in fill}
                    differs = " OR ".join(f"(t.{_q(c)} IS NULL AND s.{_q(c)} IS NOT NULL)" for c in fill)
                live = f"(t.{_q(_CURATED_DELETED)} IS NULL)"
                removes = delete_strategy == DeleteStrategy.HARD_DELETE
                loose = None
                if differs is None:
                    # No matched row is written, so none waits in delta-rs's check: the stage as
                    # it is, and the rows it lacks are the merge's to find.
                    merger = table.merge(
                        self._query(staging_table, latest), predicate=self._on(pk), source_alias="s", target_alias="t"
                    )
                    merger = merger.when_not_matched_insert(updates=values)
                    if removes:
                        merger = merger.when_not_matched_by_source_delete()
                    elif soft:
                        # The IS NULL guard keeps this idempotent, as on Postgres.
                        merger = merger.when_not_matched_by_source_update(
                            updates={_q(_CURATED_DELETED): "now()"}, predicate=live
                        )
                else:
                    gone = "TRUE" if removes else live if soft else None
                    changed = self._changed(
                        staging_table,
                        table,
                        latest,
                        [*(_q(c) for c in data_cols), "_dr_extracted_at"],
                        pk,
                        "TRUE",
                        differs,
                        gone,
                    )
                    loose = self._loose_keys(table, pk) if gone else None
                    merger = None
                    if changed or loose:
                        merger = table.merge(
                            self._changes(staging_table), predicate=self._on(pk), source_alias="s", target_alias="t"
                        )
                        if removes:
                            merger = merger.when_matched_delete(predicate="s._dr_gone")
                        elif soft:
                            merger = merger.when_matched_update(
                                updates={_q(_CURATED_DELETED): "now()"}, predicate=f"s._dr_gone AND {live}"
                            )
                        # The conditions _changed chose the rows by, again: where several of the
                        # table's rows have one key, each is written only for its own difference.
                        merger = merger.when_matched_update(
                            updates=updates, predicate=f"(NOT s._dr_gone) AND ({differs})"
                        )
                        merger = merger.when_not_matched_insert(updates=values, predicate="NOT s._dr_gone")
                        if loose and removes:
                            merger = merger.when_not_matched_by_source_delete(predicate=loose)
                        elif loose:
                            merger = merger.when_not_matched_by_source_update(
                                updates={_q(_CURATED_DELETED): "now()"}, predicate=f"{live} AND ({loose})"
                            )
                # A merge that would write nothing is not run: it makes no commit either way.
                metrics = merger.execute() if merger is not None else {}
                inserted = metrics.get("num_target_rows_inserted", 0)
                updated = metrics.get("num_target_rows_updated", 0)
                deleted = metrics.get("num_target_rows_deleted", 0)
                if soft:
                    # Delta counts a row marked deleted as updated.
                    updated, deleted = updated - marked, marked
            self._clear_marks(folder, refill)
        return merged(staged, inserted, updated, deleted)

    def _refuse_an_empty_snapshot(self, staging_table: str, table, folder: str, soft: bool) -> None:
        # As on Postgres: only live rows count under SOFT_DELETE.
        live = f" WHERE {_q(_CURATED_DELETED)} IS NULL" if soft else ""
        existing = self._scalar(staging_table, f"SELECT COUNT(*) AS n FROM final{live}", table)
        refuse_empty_snapshot(existing, folder)

    def _overwrite(self, table, latest, data_cols) -> int:
        # REPLACE: the table's rows become the deduped stage, in one commit; its schema, and the
        # markers in it, stay.
        import pyarrow as pa
        from deltalake import write_deltalake

        schema = pa.schema(table.schema().to_arrow())
        names = set(data_cols)

        def batches():
            for raw in latest:
                batch = pa.record_batch(raw)
                arrays = []
                for f in schema:
                    if f.name in names:
                        arrays.append(batch.column(f.name).cast(f.type))
                    elif f.name == _CURATED_TS or (f.name == FIRST_SEEN_AT and f.name in self.curated_columns):
                        arrays.append(batch.column("_dr_extracted_at").cast(f.type))
                    elif f.name == RUN_ID and f.name in self.curated_columns:
                        arrays.append(pa.array([self.run_id] * batch.num_rows, f.type))
                    else:
                        arrays.append(pa.nulls(batch.num_rows, f.type))
                yield pa.RecordBatch.from_arrays(arrays, schema=schema)

        feed = _Feed(schema, batches())
        with feed.raising():
            write_deltalake(table, feed.reader, mode="overwrite")
        return feed.rows

    def _clear_marks(self, folder: str, refill) -> None:
        # After the commit that filled the columns: a run that dies in between leaves the marker,
        # and the next run refills again, which changes nothing.
        if not refill:
            return
        table = self._table(folder)
        for c in refill:
            table.alter.set_column_metadata(c, {_MARK: ""})

    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
        full_snapshot: bool = False,
        refill: list[str] | None = None,
    ) -> WriteResult:
        import pyarrow as pa

        folder = self._folder(stream)
        stage = self._stages[staging_table]
        pk = primary_key_columns
        data_cols = list(stage.columns)
        update_cols = [c for c in data_cols if c not in pk]
        soft = delete_strategy == DeleteStrategy.SOFT_DELETE
        deleted_col = _q(_CURATED_DELETED)
        with _writing(folder, self.store_name):
            self._refuse_null_keys(staging_table, folder, pk)
            table = self._table(folder)
            if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A change read's snapshot that found no rows: refused, as on Postgres.
                snapshot = self._scalar(
                    staging_table,
                    "SELECT COUNT(*) AS n FROM stg WHERE (_dr_operation IS NULL) "
                    "OR (_dr_operation NOT IN ('DELETE', 'TRUNCATE'))",
                )
                if snapshot == 0:
                    self._refuse_an_empty_snapshot(staging_table, table, folder, soft=soft)
            conditions = ["_dr_operation IS DISTINCT FROM 'TRUNCATE'"]
            truncated = False
            if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A source TRUNCATE empties the table at that point in the stream: only what came
                # after the last one is applied, and every other row is deleted (SOFT_DELETE:
                # marked) in the same commit.
                truncated_at = self._scalar(
                    staging_table, "SELECT MAX(_dr_seq) AS n FROM stg WHERE _dr_operation = 'TRUNCATE'"
                )
                if truncated_at is not None:
                    truncated = True
                    conditions.append(f"_dr_seq > {int(truncated_at)}")
            else:
                conditions.append("_dr_operation IS DISTINCT FROM 'DELETE'")
            # Each condition in parentheses: DataFusion reads "a IS DISTINCT FROM 'x' AND b" as
            # "a IS DISTINCT FROM ('x' AND b)" (measured).
            where = " AND ".join(f"({c})" for c in conditions)

            # A column some event left out takes the newest value an event in the batch sent for
            # that key, else the table's current value, as on Postgres.
            omitted = {
                row["c"]
                for row in pa.table(
                    self._query(
                        staging_table,
                        f"SELECT DISTINCT UNNEST(_dr_absent) AS c FROM stg WHERE {where} AND (_dr_absent IS NOT NULL) "
                        f"AND (_dr_operation IS DISTINCT FROM 'DELETE')",
                    )
                ).to_pylist()
            } & set(update_cols)
            keys = ", ".join(_q(c) for c in pk)
            columns, extra = [], ""
            for i, c in enumerate(data_cols):
                if c not in omitted:
                    columns.append(_q(c))
                    continue
                sent = f"NOT COALESCE(array_has(_dr_absent, '{c.replace(chr(39), chr(39) * 2)}'), FALSE)"
                columns.append(
                    f"FIRST_VALUE({_q(c)}) OVER (PARTITION BY {keys} ORDER BY {sent} DESC, _dr_seq DESC) AS {_q(c)}"
                )
                extra += f", BOOL_OR({sent}) OVER (PARTITION BY {keys}) AS _dr_sent_{i}"
            ordered = ", ".join(columns)
            newest = (
                f"SELECT * FROM (SELECT {ordered}, _dr_extracted_at, _dr_operation{extra}, "
                f"ROW_NUMBER() OVER (PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn FROM stg WHERE {where}) "
                f"WHERE _dr_rn = 1"
            )
            staged = self._scalar(staging_table, "SELECT COUNT(*) AS n FROM stg")
            # The rows a delete event will remove or mark, counted before the merge: its metrics
            # don't tell them from the rows a TRUNCATE or a snapshot's absent keys remove.
            removed = 0
            if soft:
                removed = self._marks(staging_table, table, newest, pk, deletes=True, absent=False)
            elif delete_strategy == DeleteStrategy.HARD_DELETE and not truncated:
                # After a TRUNCATE every row the table had is the truncate's to remove, as on
                # Postgres and SQL Server, which empty the table before a later delete looks.
                removed = self._scalar(
                    staging_table,
                    f"SELECT COUNT(*) AS n FROM final t JOIN ({newest}) s ON {self._on(pk)} "
                    f"WHERE (s._dr_operation = 'DELETE')",
                    table,
                )
            marked = removed + (
                self._marks(staging_table, table, newest, pk, deletes=False, absent=True)
                if soft and (truncated or full_snapshot)
                else 0
            )
            sets = {}
            for i, c in enumerate(data_cols):
                if c in pk:
                    continue
                sets[_q(c)] = (
                    f"CASE WHEN s._dr_sent_{i} THEN s.{_q(c)} ELSE t.{_q(c)} END" if c in omitted else f"s.{_q(c)}"
                )
            sets[_q(_CURATED_TS)] = "s._dr_extracted_at"
            inserts = {_q(c): f"s.{_q(c)}" for c in data_cols}
            inserts[_q(_CURATED_TS)] = "s._dr_extracted_at"
            lineage = self._lineage()
            inserts.update({_q(n): v for n, v, _ in lineage})
            removes = delete_strategy == DeleteStrategy.HARD_DELETE
            if soft:
                sets[deleted_col] = "NULL"
            # A change that leaves the row as the table has it (a replayed batch, an update to a
            # column not copied) writes nothing.
            differs = self._differs(
                {c: v for c, v in sets.items() if c not in (_q(_CURATED_TS), deleted_col)},
                revives=soft,
            )
            sets.update({_q(n): v for n, v, rewritten in lineage if rewritten})
            # What each clause below writes, so the merge is given no other key (_changed): one
            # the table lacks whose last change isn't a delete, a delete of a row it has (under
            # SOFT_DELETE one not yet marked; a key it doesn't have is left alone, as on Postgres)
            # and one whose values differ from a row's.
            live = f"(t.{deleted_col} IS NULL)"
            deletes, upserts = "(s._dr_operation = 'DELETE')", "(s._dr_operation IS DISTINCT FROM 'DELETE')"
            written = []
            if removes:
                written.append(deletes)
            elif soft:
                written.append(f"({deletes} AND {live})")
            if differs:
                written.append(f"({upserts} AND ({differs}))")
            # A TRUNCATE or a snapshot takes every row the batch has no key for.
            gone = None
            if truncated or full_snapshot:
                gone = "TRUE" if removes else live if soft else None
            flags = [f"_dr_sent_{i}" for i, c in enumerate(data_cols) if c in omitted]
            changed = self._changed(
                staging_table,
                table,
                newest,
                [*(_q(c) for c in data_cols), "_dr_extracted_at", "_dr_operation", *flags],
                pk,
                upserts,
                " OR ".join(written) or "FALSE",
                gone,
            )
            loose = self._loose_keys(table, pk) if gone else None
            metrics = {}
            # A batch that would write nothing is not merged: it makes no commit either way.
            if changed or loose:
                merger = table.merge(
                    self._changes(staging_table), predicate=self._on(pk), source_alias="s", target_alias="t"
                )
                if removes:
                    merger = merger.when_matched_delete(predicate=f"{deletes} OR s._dr_gone")
                elif soft:
                    # A key's last change a DELETE marks its row, once. A key inserted or updated
                    # after its delete is live again.
                    merger = merger.when_matched_update(
                        updates={deleted_col: "now()"}, predicate=f"({deletes} OR s._dr_gone) AND {live}"
                    )
                if differs:
                    merger = merger.when_matched_update(
                        updates=sets, predicate=f"{upserts} AND (NOT s._dr_gone) AND ({differs})"
                    )
                merger = merger.when_not_matched_insert(updates=inserts, predicate=f"{upserts} AND (NOT s._dr_gone)")
                if loose and removes:
                    merger = merger.when_not_matched_by_source_delete(predicate=loose)
                elif loose:
                    merger = merger.when_not_matched_by_source_update(
                        updates={deleted_col: "now()"}, predicate=f"{live} AND ({loose})"
                    )
                metrics = merger.execute()
            # Only a snapshot has every row, so only a snapshot fills a rebuilt column.
            if full_snapshot:
                self._clear_marks(folder, refill)
        inserted, updated = metrics.get("num_target_rows_inserted", 0), metrics.get("num_target_rows_updated", 0)
        deleted = metrics.get("num_target_rows_deleted", 0)
        if soft:
            # Delta counts a row marked deleted as updated.
            updated, deleted = updated - marked, marked
        return changes_applied(staged, inserted, updated, removed, deleted)

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        # Another run's staging left on this host by a crash (local_staging.remove_stale).
        return local_staging.remove_stale(_STAGING_ROOT, active_pipeline_ids, {s.path for s in self._stages.values()})

    def drop_staging_table(self, staging_table: str) -> None:
        stage = self._stages.pop(staging_table, None)
        if stage is None:
            return
        local_staging.release(stage.path, stage.lock)

    def drop_final_table(self, stream: str) -> None:
        # Every blob under the table's folder, only when it is a Delta table. Its log goes last: a
        # drop that fails part way still finds a table there when it is tried again.
        folder = self._folder(stream)
        container = self._require_container()
        if not self._service.has_blobs(container, f"{folder}/{_DELTA_LOG}"):
            return
        blobs, _ = self._service.blobs(container, f"{folder}/")
        log = f"{folder}/{_DELTA_LOG}"
        for blob in sorted(blobs, key=lambda blob: blob.name.startswith(log)):
            self._service.delete(container, blob.name)

    def cancel(self) -> None:
        # Seen between staged batches; a merge or rewrite under way can't be interrupted.
        self._canceled = True

    def close(self) -> None:
        for staging_table in list(self._stages):
            self.drop_staging_table(staging_table)
        self._service = cast(FileStore, None)
