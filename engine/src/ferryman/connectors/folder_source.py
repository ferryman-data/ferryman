import csv
import functools
import gzip
import io
import itertools
import json
import posixpath
import re
import threading
import zlib
from abc import abstractmethod
from collections import deque
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, cast

from ferryman.connectors.arrow_hex import hex_of
from ferryman.connectors.base import BaseSource, ChangeRead, IncrementalRead, JsonText, Read, SourceSchema, StreamLevel
from ferryman.connectors.json_values import (
    _INT_RANGES,
    HALF_CHARACTER,
    _base,
    _fit,
    _json_text,
    _json_type,
    _kind,
    _wider,
)
from ferryman.connectors.object_store import _DELTA_LOG, FileStore, StoredFile, _delta_reason, _store_failed, _tables
from ferryman.enums import DiscoveryMode, Operation, ReadStrategy
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch, Record

# Added to every row: which file it came from, its row in that file, and when the file last
# changed, which is what an INCREMENTAL read follows.
FILE_COLUMN = "_file"
ROW_COLUMN = "_file_row"
MODIFIED_COLUMN = "_file_modified_at"
_PROVENANCE = {FILE_COLUMN: "text", ROW_COLUMN: "bigint", MODIFIED_COLUMN: "timestamp with time zone"}
# A Delta table's rows carry the table version they were read from instead: its files' names and
# times say nothing about which of their rows are live.
VERSION_COLUMN = "_delta_version"
# A JSON row read whole, under the json_columns setting "payload".
PAYLOAD_COLUMN = "payload"
# The stream that is the whole container, every folder included.
WHOLE_CONTAINER = "*"
# A change data feed row's kind, as the operation a CDC run stages; an update's preimage is
# left out. Within a version, deletes come first: a file a commit rewrote shows its old rows
# deleted and its new ones inserted, and the key's last row is the one kept.
_CHANGES = {"delete": Operation.DELETE, "update_postimage": Operation.UPDATE, "insert": Operation.INSERT}
# A change file VACUUM has removed, which no retry brings back.
_GONE = re.compile(r"Object at location \S+ not found")

_FORMATS = {".csv": "csv", ".parquet": "parquet", ".jsonl": "jsonl", ".ndjson": "jsonl", ".json": "json"}
# The formats read through gzip when the name ends .gz (sales.csv.gz), told by the name alone: a
# file's bytes are read as stored, whatever Content-Encoding it was given. Never .json, whose
# size limit is the stored file's, nor Parquet, which compresses inside the file.
_GZIP_FORMATS = {"csv", "jsonl"}
_NOT_GZIP = "{} isn't readable as gzip: it isn't a gzip file, or it is cut short or damaged"
_DELIMITERS = {"comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
_QUOTES = {"double": '"', "single": "'", "none": None}
# utf-8-sig reads UTF-8 and drops a byte-order mark; utf-16 needs one to know its byte order.
_ENCODINGS = {"utf-8": "utf-8-sig", "utf-16": "utf-16", "latin-1": "latin-1", "windows-1252": "cp1252"}
_CSV_DEFAULTS = {"csv_delimiter": "comma", "csv_header": True, "csv_quote": "double", "csv_encoding": "utf-8"}
# Chosen when a pipeline names no format and a folder holds as many files of two.
_FORMAT_ORDER = ("csv", "parquet", "jsonl", "json")
# Columns and types come from the newest files of a folder, not all of them: reading every file
# to plan a run would read the folder twice.
_SAMPLE_FILES = 20
# The most files a pipeline can ask one INCREMENTAL run to read (files_per_run).
_MAX_FILES_PER_RUN = 100_000
_SAMPLE_LINES = 1000
# How many blobs the folder picker looks through.
_LIST_LIMIT = 50_000
# The most folders and files one level of the folder picker lists; typing narrows a longer one.
_LEVEL_LIMIT = 5000
_CHUNK_BYTES = 1 << 20
# A read fetches a folder's files ahead, FERRYMAN_BLOB_READ_CONCURRENCY at once, each whole: a
# file up to this size, and this much in all at a time. A larger one is read as it streams.
_PREFETCH_FILE_BYTES = 8 << 20
_PREFETCH_BYTES = 64 << 20
_PARQUET_BATCH_ROWS = 10_000
# The longest value a CSV field may hold: Python's own limit is 131,072 characters, which a document
# passes. A stray quotation mark reads the rest of its file as one field, so there is one at all.
_CSV_FIELD_CHARS = 64 << 20
csv.field_size_limit(_CSV_FIELD_CHARS)
# About how much text of Parquet files is handed over as one batch (extract_batches), as the
# database sources gather theirs. A file is read _PARQUET_BATCH_ROWS at a time on either path.
_BATCH_BYTES = 8 << 20
# The canonical types a Parquet file's column has a text for (_server_text), by their names alone.
_TEXT_FORMS = frozenset(
    {"boolean", "smallint", "integer", "bigint", "numeric", "real", "double precision", "date", "text", "bytea"}
    | {"timestamp with time zone", "timestamp without time zone", "time without time zone"}
)
# A time zone whose every time is at no offset: such a timestamp's record says +00:00.
_UTC_ZONES = frozenset({"UTC", "Etc/UTC", "+00:00"})
# The days and the microseconds Python's date and datetime hold, counted from 1970.
_DAYS = (-719162, 2932896)
_MICROSECONDS = (-62135596800000000, 253402300799999999)
# A .json file is one object, parsed whole: a larger one is refused rather than held in memory.
_JSON_FILE_BYTES = 64 << 20
# An INCREMENTAL run reads from this long before the watermark, skipping the files it already read
# there by name and ETag (the checkpoint's discovery "seen"): a listing is not a snapshot, and a
# blob committed while one ran can carry an older Last-Modified than one it returned, so reading
# only past the newest time seen would skip it for good. A file rewritten under its name has a new
# ETag, and is read again.
_LOOKBACK = timedelta(minutes=10)
# How long an append blob is asked after by name, where a change feed finds the files (_place).
_APPENDING_FOR = timedelta(days=1)
# Setting a pipeline up samples the first page of a folder's names (by name, not the newest):
# listing a folder of 465,000 files took 4.5 minutes, and the wizard asked for it on every change.
_SETUP_NAMES = 5000


class _Canceled(Exception):
    pass


@dataclass
class _Found:
    # A stream's files as a run found them, oldest first: by listing the folder, or from the
    # change feed (by_feed). An INCREMENTAL read from the feed leaves those changed at or after
    # the cut-off for a later run; a listing has none.
    files: list[StoredFile]
    cutoff: datetime | None
    fmt: str | None
    by_feed: bool = False
    # Only the first _SETUP_NAMES names were listed (DiscoveryMode.SAMPLE).
    sampled: bool = False
    # When a listing started (Storage's Date): the change feed's first place after it.
    listed_at: datetime | None = None
    # The folder's prefix, for a feed run's files found by name.
    prefix: str = ""


class _Body(io.RawIOBase):
    # A file's bytes as a stream, stopping when the run is canceled.
    def __init__(self, response, canceled, reaching):
        self._response = response
        self._canceled = canceled
        self._reaching = reaching
        self._ended = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        if self._canceled():
            raise _Canceled()
        with self._reaching():
            count = self._response.readinto(buffer)
        self._ended = count == 0
        return count

    def close(self) -> None:
        # A body read to its end hands its connection back; one left part read (a CSV's header
        # row) can't carry another request, so it is closed.
        if not self.closed:
            if self._ended:
                self._response.release_conn()
            else:
                self._response.close()
        super().close()


class _RangeFile(io.RawIOBase):
    # A blob as a seekable file of ranged reads, for Parquet, whose footer is read first.
    def __init__(self, service: FileStore, container: str, blob: StoredFile, canceled):
        self._service, self._container, self._blob = service, container, blob
        self._canceled = canceled
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._blob.size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def readinto(self, buffer) -> int:
        if self._canceled():
            raise _Canceled()
        want = min(len(buffer), self._blob.size - self._pos)
        if want <= 0:
            return 0
        data = self._service.get_range(self._container, self._blob, self._pos, self._pos + want - 1)
        buffer[: len(data)] = data
        self._pos += len(data)
        return len(data)


def _no_constants(name: str):
    raise ValueError(f"{name} is not JSON")


def _arrow_type(t) -> str:
    import pyarrow as pa

    if pa.types.is_dictionary(t):
        return _arrow_type(t.value_type)
    if pa.types.is_boolean(t):
        return "boolean"
    for check, name in (
        (pa.types.is_int8, "smallint"),
        (pa.types.is_int16, "smallint"),
        (pa.types.is_uint8, "smallint"),
        (pa.types.is_int32, "integer"),
        (pa.types.is_uint16, "integer"),
        (pa.types.is_int64, "bigint"),
        (pa.types.is_uint32, "bigint"),
        (pa.types.is_float16, "real"),
        (pa.types.is_float32, "real"),
        (pa.types.is_float64, "double precision"),
        (pa.types.is_date, "date"),
        (pa.types.is_time, "time without time zone"),
    ):
        if check(t):
            return name
    if pa.types.is_uint64(t):
        return "numeric(20,0)"
    if pa.types.is_decimal(t):
        return f"numeric({t.precision},{t.scale})"
    if pa.types.is_timestamp(t):
        return "timestamp with time zone" if t.tz else "timestamp without time zone"
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return "bytea"
    if pa.types.is_nested(t):
        return "jsonb"
    return "text"


def _microseconds(batch):
    # Python's datetime and time stop at microseconds; nanosecond values are cut to them.
    import pyarrow as pa

    columns = []
    for column in batch.columns:
        t = column.type
        if pa.types.is_timestamp(t) and t.unit == "ns":
            column = column.cast(pa.timestamp("us", t.tz), safe=False)
        elif pa.types.is_time64(t) and t.unit == "ns":
            column = column.cast(pa.time64("us"), safe=False)
        columns.append(column)
    return pa.RecordBatch.from_arrays(columns, names=batch.schema.names)


class _OutOfRange(ValueError):
    # A date or time Python can't hold, which stops at the year 9999. Raised with the column's name.
    def at(self, place: str) -> PipelineConfigError:
        return PipelineConfigError(
            f"{place}: {self} holds a date or time outside the years 1 to 9999, which can't be read"
        )


def _as_rows(batch) -> list[dict]:
    batch = _microseconds(batch)
    try:
        return batch.to_pylist()
    except (ValueError, OverflowError):
        # Python's own words quote the value and name no column.
        for name, column in zip(batch.schema.names, batch.columns):
            try:
                column.to_pylist()
            except (ValueError, OverflowError):
                raise _OutOfRange(name) from None
        raise


def _plain_decimal(column, scale: int):
    # A decimal column's values written out whole, never with an exponent, which Arrow's own text
    # of a small one has: the digits of each value's whole number of 10^-scale, with the point
    # put back `scale` digits from their end.
    import pyarrow as pa
    import pyarrow.compute as pc

    kind = pa.decimal128 if pa.types.is_decimal128(column.type) else pa.decimal256
    whole = pa.Array.from_buffers(
        kind(column.type.precision, 0), len(column), column.buffers(), column.null_count, column.offset
    )
    digits = whole.cast(pa.string())
    if not scale:
        return digits
    negative = pc.starts_with(digits, "-")
    padded = pc.utf8_lpad(pc.utf8_ltrim(digits, "-"), scale + 1, "0")
    number = pc.binary_join_element_wise(
        pc.utf8_slice_codeunits(padded, 0, -scale), pc.utf8_slice_codeunits(padded, -scale), "."
    )
    return pc.binary_join_element_wise(pc.if_else(negative, "-", ""), number, "")


def _within(column, low: int, high: int) -> bool:
    import pyarrow.compute as pc

    ends = pc.min_max(column).as_py()
    return ends["min"] is None or (low <= ends["min"] and ends["max"] <= high)


class _SameName(Exception):
    pass


def _named_once(schema):
    # A Parquet file may name two columns alike; a row has one place for the name.
    seen: set[str] = set()
    for name in schema.names:
        if name in seen:
            raise _SameName(name)
        seen.add(name)
    return schema


def _column_text(column, pg_type: str):
    # One column of a Parquet file's rows as text, each value as a PostgreSQL server writes a
    # value of the folder's type for it: None when this column has no such text, or holds a
    # value whose record is not that value (a year Python has no date for, a text with U+0000).
    import pyarrow as pa
    import pyarrow.compute as pc

    t = column.type
    if pa.types.is_null(t):
        return pa.nulls(len(column), pa.string())
    if pa.types.is_dictionary(t):
        column = column.dictionary_decode()
        t = column.type
    base = _base(pg_type)
    if pa.types.is_integer(t) and base in _INT_RANGES:
        # A whole number of any width, where every one fits the folder's type, as _fit takes it.
        if not _within(column, -_INT_RANGES[base], _INT_RANGES[base] - 1):
            return None
        return column.cast(pa.string())
    if _arrow_type(t) != pg_type:
        return None
    if pa.types.is_boolean(t):
        return pc.if_else(column, "t", "f")
    if pa.types.is_integer(t):
        return column.cast(pa.string())
    if pa.types.is_decimal128(t) or pa.types.is_decimal256(t):
        return _plain_decimal(column, t.scale) if t.scale >= 0 else None
    if pa.types.is_float32(t) or pa.types.is_float64(t):
        # A real by way of the double a record carries it as, every digit of that double.
        return column.cast(pa.float64()).cast(pa.string())
    if pa.types.is_date32(t):
        return column.cast(pa.string()) if _within(column.cast(pa.int32()), *_DAYS) else None
    if pa.types.is_timestamp(t):
        if t.tz is not None and t.tz not in _UTC_ZONES:
            return None
        try:
            # Cut to microseconds, never rounded, as a record's is (_microseconds): only a finer
            # unit is cast unchecked, since a coarser one past the range would wrap into it.
            moments = column.cast(pa.timestamp("us", t.tz), safe=t.unit != "ns")
        except pa.ArrowInvalid:
            return None
        if not _within(moments.cast(pa.int64()), *_MICROSECONDS):
            return None
        text = pc.replace_substring_regex(moments.cast(pa.timestamp("us")).cast(pa.string()), r"\.?0+$", "")
        return text if t.tz is None else pc.binary_join_element_wise(text, "+00", "")
    if pa.types.is_time(t):
        clock = column.cast(pa.time64("us"), safe=False)
        return pc.replace_substring_regex(clock.cast(pa.string()), r"\.?0+$", "")
    if pa.types.is_binary(t) or pa.types.is_large_binary(t) or pa.types.is_fixed_size_binary(t):
        return pc.binary_join_element_wise(
            pa.scalar("\\x", pa.large_string()), hex_of(column), pa.scalar("", pa.large_string())
        )
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        # U+0000 is dropped from a record's text by the destinations that can't hold it.
        if pc.any(pc.match_substring(column, "\x00"), min_count=0).as_py():
            return None
        return column
    return None


def _server_text(chunk, typed: dict, known: dict | None):
    # Rows of a Parquet file as string columns, one for each copied column of the folder (`typed`,
    # with its type), each value as a PostgreSQL server writes it: made by Arrow from the file's
    # own typed values, never through a Python value. None when a record of these rows would not
    # be those values, or would not fit: a column the folder doesn't have (`known`: its columns,
    # None when the pipeline chose its own), a column of another type than the folder's, a value
    # with no such text. Such rows go as records (FolderSource._read).
    import pyarrow as pa

    names = chunk.schema.names
    if len(set(names)) != len(names) or (known is not None and any(name not in known for name in names)):
        return None
    out = {}
    for name, pg_type in typed.items():
        if name not in names:
            out[name] = pa.nulls(chunk.num_rows, pa.string())
            continue
        text = _column_text(chunk.column(name), pg_type)
        if text is None:
            return None
        out[name] = text.cast(pa.string())
    return out


def _instant_text(at: datetime) -> str | None:
    # A file's time as a PostgreSQL server writes a timestamptz in UTC; None for a time at another
    # offset, which a record carries with it.
    if at.utcoffset() != timedelta(0):
        return None
    text = f"{at:%Y-%m-%d %H:%M:%S}"
    if at.microsecond:
        text += f".{at.microsecond:06d}".rstrip("0")
    return text + "+00"


def folder_read_schema(file_discovery: dict | None = None) -> dict:
    # How a folder's files are read: a pipeline's settings, not the connection's, since one
    # store holds folders of different formats. x-when shows a field only while another has
    # that value; x-enum-titles names each choice on the form. A store that can find new files
    # another way than listing (Azure's change feed) gives file_discovery, after the name filter.
    properties: dict[str, Any] = {
        "file_format": {
            "type": "string",
            "title": "File format",
            "enum": [*_FORMAT_ORDER, "delta"],
            "x-enum-titles": {
                "csv": "CSV",
                "parquet": "Parquet",
                "jsonl": "JSON Lines",
                "json": "JSON",
                "delta": "Delta table",
            },
            "description": (
                "Only the folder's files of this format are read: .csv; .parquet; .jsonl or .ndjson, an "
                "object per line; .json, one object per file. A .csv, .jsonl or .ndjson file may be gzip, "
                "named .gz after its extension (.csv.gz). A Delta table is a folder with a _delta_log, "
                "read as the table's current rows."
            ),
        },
        "file_name_contains": {
            "type": "string",
            "title": "File names containing",
            "examples": ["_OrderPlaced_"],
            "x-when": {"file_format": list(_FORMAT_ORDER)},
            "description": (
                "Only files whose names hold this text are read, matching case, as when a folder mixes "
                "kinds of file. The name is the file's own, without its folders. Leave blank for every file."
            ),
        },
    }
    if file_discovery is not None:
        properties["file_discovery"] = file_discovery
    properties |= {
        "files_per_run": {
            "type": "integer",
            "title": "Files per run",
            # 0 is no limit: an edit keeps a setting it leaves out, so a limit is taken off by
            # writing 0, never by clearing the box.
            "minimum": 0,
            "maximum": _MAX_FILES_PER_RUN,
            "x-when": {"file_format": list(_FORMAT_ORDER)},
            "x-editable": True,
            "description": (
                "The most files one run of an incremental read takes, oldest first. The next run starts "
                "at once where it stopped, until one reaches the newest file. Blank is no limit on a new "
                "pipeline; on one that has a limit, blank keeps it and 0 takes it off."
            ),
        },
        "json_columns": {
            "type": "string",
            "title": "Columns",
            "enum": ["fields", "payload"],
            "x-enum-titles": {"fields": "One per field", "payload": f"The whole object, as {PAYLOAD_COLUMN}"},
            "default": "fields",
            "x-when": {"file_format": ["jsonl", "json"]},
            "description": (
                f"A column for each of the objects' fields, typed from their values; or each object whole "
                f"in one jsonb column, {PAYLOAD_COLUMN}, whatever fields it has."
            ),
        },
        "csv_delimiter": {
            "type": "string",
            "title": "Delimiter",
            "enum": [*_DELIMITERS, "custom"],
            "x-enum-titles": {
                "comma": "Comma (,)",
                "semicolon": "Semicolon (;)",
                "tab": "Tab",
                "pipe": "Pipe (|)",
                "custom": "Another character",
            },
            "default": "comma",
            "x-when": {"file_format": "csv"},
            "description": "What separates the fields.",
        },
        "csv_custom_delimiter": {
            "type": "string",
            "title": "Custom delimiter",
            "minLength": 1,
            "maxLength": 1,
            "examples": ["~"],
            "x-when": {"csv_delimiter": "custom"},
            "description": "One character.",
        },
        "csv_header": {
            "type": "boolean",
            "title": "First row names the columns",
            "default": True,
            "x-when": {"file_format": "csv"},
            "description": "Without a header row the columns are column_1, column_2 and so on.",
        },
        "csv_quote": {
            "type": "string",
            "title": "Quote character",
            "enum": list(_QUOTES),
            "x-enum-titles": {"double": 'Double quote (")', "single": "Single quote (')", "none": "None"},
            "default": "double",
            "x-when": {"file_format": "csv"},
            "description": "What encloses a field holding the delimiter or a line break.",
        },
        "csv_encoding": {
            "type": "string",
            "title": "Encoding",
            "enum": list(_ENCODINGS),
            "x-enum-titles": {
                "utf-8": "UTF-8",
                "utf-16": "UTF-16",
                "latin-1": "Latin-1",
                "windows-1252": "Windows-1252",
            },
            "default": "utf-8",
            "x-when": {"file_format": "csv"},
            "description": "How the files' text is encoded.",
        },
    }
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "if": {"properties": {"csv_delimiter": {"const": "custom"}}, "required": ["csv_delimiter"]},
        "then": {"required": ["csv_custom_delimiter"]},
    }


class FolderSource(BaseSource):
    # A folder of files, or a Delta table, in an object store: everything but the store itself,
    # which a subclass connects to (connect(), setting _service and _container) and tells delta-rs
    # how to reach (_delta_location). A subclass names the store in messages (store_name).
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CDC]
    cdc_prerequisites = [
        "The folder is a Delta table, with its change data feed on (delta.enableChangeDataFeed = true).",
        "No deletion vectors: delta-rs reads their changes wrongly or crashes until it ships the fixes "
        "for delta-io/delta-rs#4946 and #4948.",
        "No column mapping: delta-rs can't read a column-mapped table's change data feed.",
    ]
    namespace_separator = "/"
    browsable_streams = True
    # An INCREMENTAL read of files may stop at files_per_run, or before a file whose columns the
    # run doesn't have (extract).
    reads_in_parts = True
    store_name: str

    def _lookback(self, etag: str) -> timedelta:
        # How far behind the newest file read a file may first be listed and still be read.
        return _LOOKBACK

    @property
    def _top(self) -> str:
        # The store's word for what holds the folders, in messages: a container, a bucket.
        return self.namespace_label.lower()

    read_schema = folder_read_schema()

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._service: FileStore = cast(FileStore, None)  # set by connect()
        self._container: str | None = None
        self._schemas: dict[str, SourceSchema] = {}
        self._canceled = False
        self._full_snapshot = False
        self._version: int | None = None
        # The Delta table's own id, which a table made again in the folder doesn't have.
        self._table_id: str | None = None
        self._resume: dict | None = None
        # The newest file a read by batches took a row from: its watermark (highest_cursor).
        self._highest: datetime | None = None
        # The files discover found, which the read that follows takes instead of finding them again.
        self._listings: dict[str, _Found] = {}
        self._concurrency = 1
        # This run's place in the change feed, for discovery_checkpoint().
        self._discovered: dict | None = None

    def list_streams(self) -> list[str]:
        blobs, _ = self._service.blobs(self._require_container(), "", limit=_LIST_LIMIT)
        # A Delta table is its folder; its partition folders hold Parquet files, which read on
        # their own would include rows the table has deleted. A folder above one reads around it.
        tables = _tables(blob.name for blob in blobs)
        folders, files = set(), False
        for blob in blobs:
            if _format_of(blob.name) is None or _hidden(blob.name) or _in_table(blob.name, tables):
                continue
            files = True
            folders.update(_folders(blob.name.split("/")[:-1]))
        folders.update(t for t in tables if t)
        streams = sorted(f for f in folders if not any(t == "" or f.startswith(t + "/") for t in tables))
        return [WHOLE_CONTAINER, *streams] if files else streams

    def list_stream_level(self, under: str, search: str = "") -> StreamLevel:
        # One request per level, sized by the level, where list_streams reads every name in the
        # container. A folder is offered whether or not it holds readable files, which only
        # listing it whole would tell: one that holds none has no columns (discover).
        under = under.strip("/")
        # The rules below are checked on `under`: with a slash, a search listed inside a hidden
        # folder or a Delta table that `under` would have refused (#270).
        if "/" in search:
            raise PipelineConfigError("A search is the start of one folder's name, so it can't hold a /")
        if _hidden(under) and under:
            raise PipelineConfigError(
                f"{under} is a hidden folder (its name, or a folder's above it, starts with _ or .)"
            )
        container = self._require_container()
        base = f"{under}/" if under else ""
        # A Delta table is its folder: what it holds are its own files, never streams. Asked for
        # by name, since a long level's listing can stop before its _delta_log.
        if self._service.has_blobs(container, f"{base}{_DELTA_LOG}"):
            # A container that is one isn't read whole (list_streams offers nothing either).
            return StreamLevel(folders=[], table=bool(under))
        folders, cut = self._service.level(container, base + search, _LEVEL_LIMIT)
        shown = sorted(f for f in folders if not _hidden(posixpath.basename(f)))
        return StreamLevel(folders=shown, whole=None if under else WHOLE_CONTAINER, cut=cut)

    def discover(self, stream: str) -> SourceSchema:
        container = self._require_container()
        known = self._known(container, stream)
        if known is not None:
            self._schemas[stream] = known
            return known
        found = self._find(container, stream, sample=self.discovery_mode == DiscoveryMode.SAMPLE)
        if self.discovery_mode == DiscoveryMode.RUN:
            # A listing is a request per 5,000 files, minutes for a large folder: the read that
            # follows takes this one rather than listing again.
            self._listings[stream] = found
        files, fmt = found.files, found.fmt
        if fmt == "delta":
            if self.read_options.get("files_per_run"):
                # A table found by its _delta_log, with no file_format chosen for part_problem to read.
                problem = self.part_problem(ReadStrategy.INCREMENTAL, {**self.read_options, "file_format": "delta"})
                raise PipelineConfigError(cast(str, problem))
            schema = self._discover_delta(container, stream)
            self._schemas[stream] = schema
            return schema
        options = self._settings(fmt)
        # The folder's columns as the last run had them, widened by the newest files: from the
        # change feed, those are only the files that changed.
        # Or, listed, as the last run saved them: a column only older files have is kept, and
        # so is what a read widened for a file that didn't fit (_widened).
        columns: dict[str, str | None] = dict((self.discovery_position or {}).get("columns") or {})
        if (files or columns) and options.get("json_columns") == "payload":
            columns = {PAYLOAD_COLUMN: "jsonb"}
        elif files:
            # Oldest first, so a column keeps its place as the folder gains newer ones.
            for blob in files[-_SAMPLE_FILES:]:
                for name, pg_type in self._sample(container, blob, cast(str, fmt), options):
                    if name in _PROVENANCE:
                        raise PipelineConfigError(
                            f"{blob.name} has a column named {name}, which Ferryman adds to every row from a file"
                        )
                    columns[name] = _wider(columns.get(name), pg_type)
        schema = self._schema_of(stream, columns, options, sampled=found.sampled)
        self._schemas[stream] = schema
        return schema

    @staticmethod
    def _schema_of(stream: str, columns: dict, options: dict, sampled: bool = False) -> SourceSchema:
        data = {name: t or "text" for name, t in columns.items()}
        return SourceSchema(
            stream=stream,
            columns={**data, **_PROVENANCE} if data else {},
            not_null=set(_PROVENANCE) if data else set(),
            cursor_columns=[MODIFIED_COLUMN],
            read_options=options,
            sampled=sampled,
            # Files, not a Delta table: there is no change feed to read.
            cdc=False,
        )

    def _known(self, container: str, stream: str) -> SourceSchema | None:
        # The columns, for setting up or editing a pipeline, without listing the folder: the
        # whole object is one column whatever the files hold, and the edit form takes those the
        # last run saved. A run always finds its files. The folder and the feed are checked as a
        # read checks them.
        if self.discovery_mode == DiscoveryMode.RUN:
            return None
        chosen = self.read_options.get("file_format")
        if chosen is None or chosen == "delta":
            return None
        options = self._settings(chosen)
        saved = (self.discovery_position or {}).get("columns") if self.discovery_mode == DiscoveryMode.SAVED else None
        if options.get("json_columns") == "payload":
            columns = {PAYLOAD_COLUMN: "jsonb"}
        elif saved is not None:
            columns = dict(saved)
        else:
            return None
        self._folder(container, stream)
        if options.get("file_discovery") == "change_feed":
            self._feed_ready()
        return self._schema_of(stream, columns, options)

    def extract(self, stream: str, state: Read | None) -> Iterator[Record]:
        return cast(Iterator[Record], self._read(stream, state, None))

    # A Parquet file's rows go as batches of text in the forms a PostgreSQL server writes
    # (_server_text), whatever the read: its early end falls between files, as a record read's.
    batch_text = "postgres"
    parts_by_batches = True

    def hands_over(self, stream: str, columns: list[str]) -> bool:
        # Only Parquet files, and only when each copied column is of a type their rows have a
        # text for. Which rows then go as text is each file's own answer (_server_text).
        found, schema = self._listings.get(stream), self._schemas.get(stream)
        if found is None or schema is None or found.fmt != "parquet":
            return False
        return all(_base(schema.columns.get(c) or "") in _TEXT_FORMS for c in columns)

    def carried_as_text(self, stream: str, columns: list[str]) -> set[str]:
        schema = self._schemas.get(stream)
        return {c for c in columns if schema is not None and schema.columns.get(c) == "text"}

    def highest_cursor(self):
        return self._highest

    def extract_batches(
        self, stream: str, columns: list[str], read: IncrementalRead | None = None
    ) -> Iterator[Batch | list[Record]]:
        # What extract gives, file by file in its order: the rows that have a text as batches, the
        # rest as the records extract makes of them, gathered into lists.
        self._highest = None
        records: list[Record] = []
        for item in self._read(stream, read, columns):
            if isinstance(item, Record):
                self._highest = _later(self._highest, item.data[MODIFIED_COLUMN])
                records.append(item)
                if len(records) >= _PARQUET_BATCH_ROWS:
                    yield records
                    records = []
                continue
            if records:
                yield records
                records = []
            yield item
        if records:
            yield records

    def _read(self, stream: str, state: Read | None, columns: list[str] | None) -> Iterator[Record | Batch]:
        # The read itself. `columns`: None for records alone, else the columns a batch holds, in
        # their order, and a Parquet file's rows are handed over as batches where they have a text.
        container = self._require_container()
        schema = self._schemas.get(stream) or self.discover(stream)
        found = self._listings.pop(stream, None)
        if found is None or (found.by_feed and not self.discovery_position):
            # A refill reads every file: the executor clears the place in the feed for it.
            found = self._find(container, stream)
        files, fmt = found.files, found.fmt
        self._resume = None
        self._discovered = None
        incremental = state if isinstance(state, IncrementalRead) else None
        limit = incremental.row_limit if incremental is not None else None
        if limit and fmt == "delta":
            raise PipelineConfigError(self.row_cap_problem({"file_format": "delta"}))
        if isinstance(state, ChangeRead) and fmt != "delta":
            raise PipelineConfigError(
                f"CDC reads a Delta table's change data feed; {stream.strip('/')} isn't a Delta table"
            )
        if fmt == "delta":
            yield from self._extract_delta(container, stream, schema, state)
            return
        options = self._settings(fmt)
        if incremental is not None:
            if incremental.cursor_column != MODIFIED_COLUMN:
                raise PipelineConfigError(
                    f"A folder of files is read incrementally only by {MODIFIED_COLUMN}, "
                    f"not {incremental.cursor_column!r}"
                )
            files, together = self._unread(container, found, incremental, limit)
        else:
            together = 0
        data_columns = {c: t for c, t in schema.columns.items() if c not in _PROVENANCE}
        typed = self._copied(data_columns)
        payload = options.get("json_columns") == "payload"
        # A read in parts (the executor's `parts`: an INCREMENTAL read that isn't a refill) may end
        # early, and the next run carries on: at files_per_run, or before a file that doesn't fit.
        parts = incremental is not None and incremental.parts
        file_limit = self.read_options.get("files_per_run") if parts else None
        count = 0
        # Batches are made only of Parquet's rows: its files are read a batch of rows at a time.
        chunked = columns is not None and fmt == "parquet"
        known = data_columns if self.copied_columns is None else None
        held: list = []
        size = 0

        def gathered() -> Iterator[Batch]:
            # The rows waiting as text, as one batch: before any record, so that every row is
            # staged in the read's order, and before the read ends.
            nonlocal held, size
            if held:
                import pyarrow as pa

                rows, held, size = pa.concat_tables(held), [], 0
                yield Batch(stream=stream, rows=rows, extracted_at=datetime.now(timezone.utc), text=self.batch_text)

        fetched = self._fetched(container, files)
        try:
            for index, (blob, fetch) in enumerate(fetched):
                capped = (limit and count >= limit) or (file_limit and index >= file_limit)
                if capped and index >= together:
                    # Capped at a file's end, never inside one: the next run starts at the next file.
                    # Checked before the file's own fetch is waited on, so one fetched ahead past the
                    # cap can't fail the run.
                    yield from gathered()
                    self._stop(found, data_columns, cast(IncrementalRead, incremental), files, index)
                    return
                rows = cast(
                    Generator, self._rows(container, blob, cast(str, fmt), options, data=fetch(), chunked=chunked)
                )
                try:
                    row_number = 0
                    for piece in rows:
                        if chunked:
                            text = self._as_text(piece, blob, row_number, typed, known, cast(list, columns))
                            if text is not None:
                                row_number += piece.num_rows
                                count += piece.num_rows
                                self._highest = _later(self._highest, blob.modified)
                                held.append(text)
                                size += text.nbytes
                                if size >= _BATCH_BYTES:
                                    yield from gathered()
                                continue
                            yield from gathered()
                            try:
                                listed = _as_rows(piece)
                            except _OutOfRange as exc:
                                raise exc.at(blob.name) from None
                        else:
                            listed = [piece]
                        for row in listed:
                            row_number += 1
                            count += 1
                            if payload:
                                try:
                                    whole = JsonText(_json_text(row))
                                except ValueError:
                                    raise PipelineConfigError(
                                        f"{blob.name}, row {row_number} holds {HALF_CHARACTER}"
                                    ) from None
                                yield self._record(stream, blob, row_number, {PAYLOAD_COLUMN: whole})
                                continue
                            # A column list never copies a column the newest files don't have (#210).
                            unknown = [c for c in row if c not in data_columns] if self.copied_columns is None else []
                            values, misfit = {}, None
                            if not unknown:
                                for column, pg_type in typed.items():
                                    try:
                                        values[column] = _fit(row.get(column), pg_type)
                                    except ValueError:
                                        misfit = column
                                        break
                            if not unknown and misfit is None:
                                yield self._record(stream, blob, row_number, values)
                                continue
                            # A file that doesn't fit the run's columns: an older one with a column
                            # the folder's files have since dropped, or a value its column's type
                            # can't hold. Read in parts, the run ends before the file, keeping the
                            # columns made wide enough for it, and the next run reads it. The rows
                            # of it already read fit, and are read again; writes dedup on the key.
                            # Never under APPEND once a row of the file is read: the row read again
                            # would not replace it, so a key the file holds twice would keep its
                            # first row, where the file read whole keeps its last. Nor once a row of a
                            # late file's replay is read, which the next run reads again from its start.
                            rows.close()
                            reread = row_number > 1 or (index < together and count > 1)
                            wider = (
                                self._widened(container, blob, cast(str, fmt), options, data_columns, row, typed)
                                if parts and (not reread or cast(IncrementalRead, incremental).rewrites)
                                else None
                            )
                            if wider is None:
                                if unknown:
                                    raise PipelineConfigError(
                                        f"{blob.name} has a column the folder's newest files don't ({unknown[0]}): "
                                        f"columns come from the newest {_SAMPLE_FILES} files"
                                    )
                                pg_type = typed[cast(str, misfit)]
                                raise PipelineConfigError(
                                    f"{blob.name}, row {row_number}: {misfit} holds {_kind(row[misfit])}, which "
                                    f"doesn't fit its type {pg_type}, worked out from the folder's newest files"
                                )
                            # Among a late file's replay nothing counts as read: stopped part way, the
                            # files after this one would never be read again, and an older row would stand.
                            self._stop(
                                found,
                                wider,
                                cast(IncrementalRead, incremental),
                                files,
                                index if index >= together else 0,
                            )
                            return
                finally:
                    rows.close()
            yield from gathered()
        finally:
            cast(Generator, fetched).close()
        self._discovered = self._place(found, data_columns, incremental, files)

    def _stop(self, found: _Found, columns: dict, state: IncrementalRead, files: list[StoredFile], read: int) -> None:
        # A read that ends after the first `read` of its files: where the next run carries on, as a
        # capped read says it, and the place that counts only those files as read. With none read,
        # the position is just before the first file.
        if read:
            self._resume = {"cursor": files[read - 1].modified, "key": [files[read - 1].name]}
        else:
            self._resume = {"cursor": files[0].modified, "key": [""]}
        self._discovered = self._place(found, columns, state, files[:read])

    def _widened(
        self, container: str, blob: StoredFile, fmt: str, options: dict, columns: dict, row: dict, typed: dict
    ) -> dict | None:
        # The folder's columns made to hold this file too, by its own sample and the row that
        # didn't fit; None when that row still doesn't fit them, which nothing wider would mend.
        wider: dict[str, str | None] = dict(columns)
        found = self._sample(container, blob, fmt, options)
        if fmt in ("jsonl", "json"):
            found = [*found, *((name, _json_type(value)) for name, value in row.items())]
        for name, pg_type in found:
            if name in _PROVENANCE:
                raise PipelineConfigError(
                    f"{blob.name} has a column named {name}, which Ferryman adds to every row from a file"
                )
            wider[name] = _wider(wider.get(name), pg_type)
        if self.copied_columns is None and any(name not in wider for name in row):
            return None
        for column in typed:
            try:
                _fit(row.get(column), wider[column] or "text")
            except ValueError:
                return None
        return wider

    def _unread(self, container: str, found: _Found, state: IncrementalRead, limit) -> tuple[list[StoredFile], int]:
        # The files an INCREMENTAL run reads, in the read's (Last-Modified, name) order, and how many
        # of the first a capped run reads before it may stop. With the last run's record (discovery's
        # "newest" and "seen"): every file from _LOOKBACK before the newest file read so far, less
        # those already read there, whatever the write mode. A capped pass's remaining files and a
        # file listed late behind it are both among them, so no position is needed. The feed's
        # cut-off holds back only files not yet read.
        files = found.files
        fresh = [f for f in files if found.cutoff is None or f.modified < found.cutoff]
        position = self.discovery_position or {}
        if position.get("newest") is None:
            # No record (a first run, a restart, a refill, a checkpoint from before it): past a capped
            # part's last file, else from _LOOKBACK before the watermark; writes dedup on the key.
            resume = state.resume
            if resume is not None:
                after = (_watermark_time(resume["cursor"], found, self._top), resume["key"][0])
                return [f for f in fresh if (f.modified, f.name) > after], 0
            if state.cursor_value is None:
                return fresh, 0
            since = _watermark_time(state.cursor_value, found, self._top)
            start = min(
                ((f.modified, f.name) for f in fresh if f.modified > since - self._lookback(f.etag)), default=None
            )
            if start is None:
                return [], 0
            # With every file after the first of them, and no stop before the watermark, as for a
            # late file below: one looked back for further than the rest (S3Source._lookback) would
            # else end with its older rows over theirs.
            again = [f for f in fresh if (f.modified, f.name) >= start]
            return again, sum(1 for f in again if f.modified <= since)
        newest = datetime.fromisoformat(position["newest"])
        read = _seen(position)
        seen = {(name, _etag(etag)) for name, etag, _ in read}
        # The last file read, in the read's order: a file of its time with a name before it is late
        # too. Only a watermark's time when the record began without the file at it.
        last = max([(modified, name) for name, _, modified in read] + [(newest, "")])
        unread = [
            f for f in fresh if f.modified > newest - self._lookback(f.etag) and (f.name, _etag(f.etag)) not in seen
        ]
        late = [f for f in unread if (f.modified, f.name) < last]
        if not late:
            return unread, 0
        # A file listed behind one already read: it and every file after it in the window, read
        # again in order, so a key both hold ends with the newer file's row, as in one run. A capped
        # run doesn't stop among them, or the older row would stand. The files already read are
        # taken as they are now: from the listing, which holds every one of them, whether "seen"
        # still names it or not (S3Source._lookback), or for the feed, whose candidates and cut-off
        # can leave them out, by their names, less those a Delta table has taken in since.
        first = (late[0].modified, late[0].name)
        if not found.by_feed:
            now = {f.name: f for f in files if (f.modified, f.name) >= first}
        else:
            names = {f.name for f in unread if (f.modified, f.name) >= first}
            names |= {name for name, _, modified in read if (modified, name) >= first}
            now = {f.name: f for f in files if f.name in names}
            missing = self._outside_tables(container, found.prefix, sorted(names - now.keys()))
            now |= {b.name: b for b in self._properties(container, missing)}
        replay = sorted(now.values(), key=lambda b: (b.modified, b.name))
        return replay, sum(1 for f in replay if (f.modified, f.name) <= last)

    def _place(
        self, found: _Found, columns: dict, state: IncrementalRead | None, read: list[StoredFile]
    ) -> dict | None:
        # What the next INCREMENTAL run needs to find what changed: the newest file read so far and
        # the files read within _LOOKBACK of it ("seen"), and for the change feed, where it reads from.
        if state is None:
            return None
        # The newest file read so far, never moving back: the executor's watermark is this run's
        # newest row, which a run reading only a file listed late, or files with no rows, leaves
        # behind it. Without a record, the watermark stands in. A file a feed run's replay read at
        # or past its cut-off (rewritten since it was read) doesn't move it, or a file before it
        # the feed hasn't shown yet would fall out of the window; it stays in "seen", so such a
        # file is read as late, with it after.
        before = (self.discovery_position or {}).get("newest") or state.cursor_value
        held = found.cutoff if found.by_feed else None
        newest = max(
            [b.modified for b in read if held is None or b.modified < held]
            + ([_watermark_time(before, found, self._top)] if before else []),
            default=None,
        )
        seen: dict[tuple[str, str], datetime] = {}
        if newest is not None:
            # Kept while within the look-back of newest, and any past it.
            for name, etag, modified in [
                *_seen(self.discovery_position),
                *((b.name, b.etag, b.modified) for b in read),
            ]:
                if modified > newest - self._lookback(etag):
                    seen[(name, _etag(etag))] = modified
        # With the folder's columns, which the next run's discover starts from.
        place: dict = {
            "newest": newest.isoformat() if newest else None,
            "seen": [[name, etag, modified.isoformat()] for (name, etag), modified in sorted(seen.items())],
            "columns": dict(columns),
        }
        if self.read_options.get("file_discovery") != "change_feed":
            return place
        # The feed records an append blob's creation and none of its appends: one not yet read, or
        # still being written to, is asked after by its name each run.
        now = found.cutoff or found.listed_at
        appending = [
            f.name
            for f in found.files
            if f.appends
            and (
                newest is None
                or (f.modified > newest - self._lookback(f.etag) and (f.name, _etag(f.etag)) not in seen)
                or now is None
                or f.modified > now - _APPENDING_FOR
            )
        ]
        if appending:
            place["appending"] = appending
        # Before the feed place, every file was read or was at or below the watermark. After a
        # capped run's last file, since its pass carries on there; else after this run's cut-off
        # (a listing's start), never before the last run's place.
        if self._resume is not None:
            at = self._resume["cursor"]
            if held is not None:
                at = min(at, held)
        elif found.by_feed:
            at = found.cutoff
            before = (self.discovery_position or {}).get("from")
            if before:
                at = max(cast(datetime, at), datetime.fromisoformat(before))
        else:
            at = found.listed_at
        if at is None:
            return place
        return {**place, "from": at.isoformat()}

    def _fetched(
        self, container: str, files: list[StoredFile]
    ) -> Iterator[tuple[StoredFile, Callable[[], bytes | None]]]:
        # Each file in the order given, with what waits for its bytes: fetched ahead, up to
        # _concurrency at once on threads of their own, so a folder of many small files isn't a
        # round trip after a round trip. The order is the read's: the newer file's row wins a
        # key, and a capped read stops at a file's end. A file too large to hold, or a read of
        # one at a time, gives None and is read as it streams, as every file was.
        if self._concurrency <= 1:
            for blob in files:
                yield blob, _nothing
            return
        service, stop = self._service, threading.Event()

        def canceled() -> bool:
            return self._canceled or stop.is_set()

        pool = ThreadPoolExecutor(self._concurrency, thread_name_prefix="blob-read")
        window: deque = deque()
        held, upcoming = 0, iter(files)
        try:
            while True:
                # The first file whatever is held, or a read would never begin.
                while not window or (len(window) < self._concurrency and held < _PREFETCH_BYTES):
                    ahead = next(upcoming, None)
                    if ahead is None:
                        break
                    blob = ahead
                    if blob.size > _PREFETCH_FILE_BYTES:
                        window.append((blob, None))
                    else:
                        window.append((blob, pool.submit(_download, service, container, blob, canceled)))
                        held += blob.size
                if not window:
                    return
                blob, future = window.popleft()
                if future is None:
                    yield blob, _nothing
                    continue
                held -= blob.size
                yield blob, functools.partial(_result, future)
        finally:
            # Fetches still running stop at their next chunk: no thread outlives the read.
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)

    def _copied(self, data_columns: dict) -> dict:
        # Only the columns the pipeline copies are typed (#210): a value left out never fails a run.
        # Worked out once a read, not once a row.
        if self.copied_columns is None:
            return data_columns
        copied = set(self.copied_columns)
        return {c: t for c, t in data_columns.items() if c in copied}

    @staticmethod
    def _as_text(chunk, blob: StoredFile, before: int, typed: dict, known: dict | None, columns: list[str]):
        # Rows of a Parquet file, `before` of its rows before them, as a batch's table: the copied
        # columns' text (_server_text) and the file's own three, as a record carries them. None
        # when the rows have no such text.
        import pyarrow as pa

        modified = _instant_text(blob.modified)
        text = _server_text(chunk, typed, known) if modified is not None else None
        if text is None or not all(c in text or c in _PROVENANCE for c in columns):
            return None
        count = chunk.num_rows
        text[FILE_COLUMN] = pa.repeat(pa.scalar(blob.name, pa.string()), count)
        text[ROW_COLUMN] = pa.array(range(before + 1, before + count + 1), pa.int64()).cast(pa.string())
        text[MODIFIED_COLUMN] = pa.repeat(pa.scalar(modified, pa.string()), count)
        return pa.table([text[c] for c in columns], names=columns)

    @staticmethod
    def _record(stream: str, blob: StoredFile, row_number: int, values: dict) -> Record:
        values[FILE_COLUMN] = blob.name
        values[ROW_COLUMN] = row_number
        values[MODIFIED_COLUMN] = blob.modified
        return Record(stream=stream, data=values, extracted_at=datetime.now(timezone.utc))

    def _require_container(self) -> str:
        if not self._container:
            raise PipelineConfigError(f"Choose a {self._top}: the connection doesn't name one")
        return self._container

    def _files(
        self,
        container: str,
        stream: str,
        limit: int | None = None,
    ) -> tuple[list[StoredFile], datetime | None, str | None, bool]:
        # The folder's files of the pipeline's format, oldest first (when two rows share a key,
        # the newer file's wins), and that format. With none set, the format most of its files
        # have: what the wizard offers first, and how a pipeline made before formats were a
        # pipeline setting reads.
        prefix, delta = self._folder(container, stream)
        if delta:
            return [], None, "delta", True
        chosen = self.read_options.get("file_format")
        contains = self.read_options.get("file_name_contains") or None
        blobs, started = self._service.blobs(container, prefix, limit=limit, ranges=self._concurrency)
        # The files of a Delta table below are the table's, and include rows it has deleted.
        tables = _tables(blob.name[len(prefix) :] for blob in blobs)
        found: dict[str, list[StoredFile]] = {}
        for blob in blobs:
            inside = blob.name[len(prefix) :]
            fmt = _format_of(blob.name)
            if fmt is None or _hidden(inside) or _in_table(inside, tables):
                continue
            if contains and contains not in posixpath.basename(blob.name):
                continue
            found.setdefault(fmt, []).append(blob)
        fmt = chosen or next(iter(sorted(found, key=lambda f: (-len(found[f]), _FORMAT_ORDER.index(f)))), None)
        files = sorted(found.get(cast(str, fmt), []), key=lambda b: (b.modified, b.name))
        # Whether every name was listed, or only the first `limit`.
        return files, started, fmt, limit is None or len(blobs) < limit

    @classmethod
    def discovery_summary(cls, discovery: dict) -> dict:
        # The files read in the last _LOOKBACK, thousands a run in a busy folder, as how many.
        seen = discovery.get("seen")
        if not isinstance(seen, list):
            return discovery
        return {**{k: v for k, v in discovery.items() if k not in ("seen", "appending")}, "seen_files": len(seen)}

    @classmethod
    def stream_place(cls, stream: str) -> str:
        # The folder, as _folder reads it: "/orders/" and "orders" are one folder.
        return stream if stream == WHOLE_CONTAINER else stream.strip("/")

    def _folder(self, container: str, stream: str) -> tuple[str, bool]:
        # The stream's prefix in the container, and whether it is a Delta table; refused when it
        # can't be read as the pipeline's format says.
        whole = stream == WHOLE_CONTAINER
        folder = "" if whole else stream.strip("/")
        if not folder and not whole:
            raise PipelineConfigError(f"Choose a folder, or {WHOLE_CONTAINER} for the whole {self._top}")
        chosen = self.read_options.get("file_format")
        if whole and self._service.has_blobs(container, _DELTA_LOG):
            raise PipelineConfigError(f"The {self._top} is itself a Delta table: a Delta table is read from a folder")
        if not whole and self._is_delta(container, folder):
            if chosen not in (None, "delta"):
                raise PipelineConfigError(
                    f"{folder} is a Delta table: read as {chosen} files it would include rows the table "
                    f"has deleted. Choose Delta table as its file format"
                )
            if self.read_options.get("file_name_contains"):
                raise PipelineConfigError(f"{folder} is a Delta table, read whole: leave File names containing blank")
            return folder + "/", True
        if chosen == "delta":
            where = f"The {self._top}" if whole else folder
            raise PipelineConfigError(f"{where} isn't a Delta table: it has no {_DELTA_LOG.rstrip('/')} folder")
        return (folder + "/" if folder else ""), False

    def _find(self, container: str, stream: str, sample: bool = False) -> _Found:
        # The stream's files as this run finds them: from the change feed when the pipeline reads
        # it and has a place in it, else by listing the folder.
        if self.read_options.get("file_discovery") == "change_feed":
            if self.discovery_mode != DiscoveryMode.RUN:
                # Setting up or editing: the feed is checked, never read.
                self._feed_ready()
            elif (found := self._from_feed(container, stream)) is not None:
                return found
        if sample:
            # Setting a pipeline up: one page of names, not the folder's every file.
            files, _, fmt, whole = self._files(container, stream, limit=_SETUP_NAMES)
            return _Found(files, None, fmt, sampled=not whole)
        files, started, fmt, _ = self._files(container, stream)
        return _Found(files, None, fmt, listed_at=started)

    def _properties(self, container: str, names: list[str]) -> list[StoredFile]:
        # The named files as they are now, HEADed at once; those gone since are left out.
        if not names:
            return []
        with ThreadPoolExecutor(self._concurrency, thread_name_prefix="blob-head") as pool:
            return [b for b in pool.map(lambda n: self._service.properties(container, n), names) if b is not None]

    # A store with a change feed (Azure's) finds an INCREMENTAL run's files from it, under the read
    # option file_discovery: change_feed. These are a store without one: always a listing.
    def _from_feed(self, container: str, stream: str) -> _Found | None:
        return None

    def _feed_ready(self) -> Any:
        return None

    def _outside_tables(self, container: str, prefix: str, names: list[str]) -> list[str]:
        # The names not inside a Delta table below the folder, whose files hold rows the table has
        # deleted. A listing sees each table's _delta_log among its names; the feed names only what
        # changed, so each folder above a file is asked once.
        tables: dict[str, bool] = {}

        def is_table(folder: str) -> bool:
            if folder not in tables:
                tables[folder] = self._service.has_blobs(container, f"{prefix}{folder}/{_DELTA_LOG}")
            return tables[folder]

        out = []
        for name in names:
            parts = name[len(prefix) :].split("/")[:-1]
            if not any(is_table("/".join(parts[: i + 1])) for i in range(len(parts))):
                out.append(name)
        return out

    def _settings(self, fmt: str | None) -> dict:
        # The pipeline's settings as this read uses them: the format, the file name filter when
        # set, and every option of the format with its default filled in, so a pipeline made from
        # them reads exactly this way.
        if not fmt:
            return {}
        out: dict[str, Any] = {"file_format": fmt}
        if self.read_options.get("file_name_contains"):
            out["file_name_contains"] = self.read_options["file_name_contains"]
        if fmt != "delta" and self.read_options.get("files_per_run"):
            out["files_per_run"] = self.read_options["files_per_run"]
        if fmt != "delta" and "file_discovery" in self.read_schema["properties"]:
            out["file_discovery"] = self.read_options.get("file_discovery", "listing")
        if fmt == "csv":
            given = {k: v for k, v in self.read_options.items() if k.startswith("csv_")}
            out.update(_CSV_DEFAULTS, **given)
        elif fmt in ("jsonl", "json"):
            out["json_columns"] = self.read_options.get("json_columns", "fields")
        return out

    def _sample(self, container: str, blob: StoredFile, fmt: str, options: dict) -> list[tuple[str, str | None]]:
        if fmt == "parquet":
            import pyarrow.parquet as pq

            (schema,) = self._parquet(container, blob, lambda f: [_named_once(pq.read_schema(f))])
            return [(field.name, _arrow_type(field.type)) for field in schema]
        if fmt == "csv":
            header: Any = next(self._rows(container, blob, fmt, options, header_only=True), [])
            return [(name, "text") for name in header]
        types: dict[str, str | None] = {}
        for i, row in enumerate(self._rows(container, blob, fmt, options)):
            if i >= _SAMPLE_LINES:
                break
            for name, value in row.items():
                types[name] = _wider(types.get(name), _json_type(value))
        return list(types.items())

    def _rows(
        self,
        container: str,
        blob: StoredFile,
        fmt: str,
        options: dict,
        header_only: bool = False,
        data: bytes | None = None,
        chunked: bool = False,
    ) -> Iterator:
        # From `data` when the file was fetched ahead (_fetched), else read as it streams.
        # `chunked`: a Parquet file's rows as Arrow gives them, a batch of rows at a time.
        if fmt == "parquet":
            yield from self._parquet(container, blob, self._parquet_chunks if chunked else self._parquet_rows, data)
            return
        if fmt == "json" and blob.size > _JSON_FILE_BYTES:
            raise PipelineConfigError(
                f"{blob.name} is {blob.size >> 20} MiB; a .json file is read as one object, up to "
                f"{_JSON_FILE_BYTES >> 20} MiB"
            )
        if _gzipped(blob.name) and blob.size == 0:
            # No gzip file is empty, and GzipFile reads one as a file with no rows.
            raise PipelineConfigError(_NOT_GZIP.format(blob.name))
        body = (
            io.BytesIO(data)
            if data is not None
            else _Body(self._service.get(container, blob), lambda: self._canceled, self._service.reaching)
        )
        # Decompressed as it is read, never whole: a fetched file is held as stored.
        content = gzip.GzipFile(fileobj=io.BufferedReader(body, _CHUNK_BYTES)) if _gzipped(blob.name) else body
        try:
            if fmt == "csv":
                yield from self._csv_rows(blob, content, options, header_only)
            elif fmt == "json":
                yield self._json_object(blob, content)
            else:
                yield from self._jsonl_rows(blob, content)
        except _Canceled:
            raise RuntimeError("The read was canceled") from None
        except (gzip.BadGzipFile, EOFError, zlib.error):
            # In our words: gzip's own name the bytes it found.
            raise PipelineConfigError(_NOT_GZIP.format(blob.name)) from None
        finally:
            body.close()

    def _csv_rows(self, blob: StoredFile, body, options: dict, header_only: bool):
        encoding = options["csv_encoding"]
        text = io.TextIOWrapper(io.BufferedReader(body, _CHUNK_BYTES), encoding=_ENCODINGS[encoding], newline="")
        reader = csv.reader(text, **_dialect(options))
        try:
            first = next(reader, None)
            if first is None:
                return
            rows: Iterator[list[str]]
            if options["csv_header"]:
                header = first
                if any(not name for name in header) or len(set(header)) != len(header):
                    raise PipelineConfigError(f"{blob.name}: the first row must name every column once")
                rows = reader
            else:
                header = [f"column_{i}" for i in range(1, len(first) + 1)]
                rows = itertools.chain([first], reader)
            if header_only:
                yield header
                return
            for fields in rows:
                if not fields:
                    continue
                if len(fields) != len(header):
                    raise PipelineConfigError(
                        f"{blob.name}, line {reader.line_num}: {len(fields)} fields where the first row has {len(header)}"
                    )
                # CSV can't tell an empty value from none; an empty field is NULL, as Spark reads it.
                yield {name: value if value != "" else None for name, value in zip(header, fields)}
        except (csv.Error, UnicodeError) as exc:
            raise PipelineConfigError(
                f"{blob.name}, line {reader.line_num} isn't readable as {encoding} CSV: {exc}"
            ) from exc

    def _jsonl_rows(self, blob: StoredFile, body):
        for number, line in enumerate(io.BufferedReader(body, _CHUNK_BYTES), 1):
            try:
                text = line.decode("utf-8-sig" if number == 1 else "utf-8").strip()
                if not text:
                    continue
                row = json.loads(text, parse_float=Decimal, parse_constant=_no_constants)
            except (ValueError, UnicodeDecodeError) as exc:
                raise PipelineConfigError(f"{blob.name}, line {number} isn't JSON: {exc}") from exc
            if not isinstance(row, dict):
                raise PipelineConfigError(f"{blob.name}, line {number} is not a JSON object")
            yield row

    def _json_object(self, blob: StoredFile, body) -> dict:
        # A .json file is one row. JSON Lines named .json fails here: the first line's object is
        # followed by more.
        try:
            text = io.BufferedReader(body, _CHUNK_BYTES).read().decode("utf-8-sig")
            row = json.loads(text, parse_float=Decimal, parse_constant=_no_constants)
        except (ValueError, UnicodeDecodeError) as exc:
            raise PipelineConfigError(
                f"{blob.name} isn't one JSON object: {exc}. A file of an object per line is JSON Lines, named .jsonl"
            ) from exc
        if not isinstance(row, dict):
            raise PipelineConfigError(f"{blob.name} isn't one JSON object: a .json file is read as one row")
        return row

    def _parquet(self, container: str, blob: StoredFile, read, data: bytes | None = None) -> Iterator:
        # What read(file) yields, the file open throughout: a batch of rows at a time, so a
        # large file is never held whole. One fetched ahead is read from its bytes.
        try:
            import pyarrow as pa
        except ImportError as exc:
            raise PipelineConfigError(
                "Parquet support isn't installed: the engine needs its azureblob extra (pyarrow)"
            ) from exc
        opened = (
            io.BytesIO(data)
            if data is not None
            else io.BufferedReader(_RangeFile(self._service, container, blob, lambda: self._canceled), _CHUNK_BYTES)
        )
        with opened as f:
            try:
                yield from read(f)
            except _Canceled:
                raise RuntimeError("The read was canceled") from None
            except _SameName as exc:
                raise PipelineConfigError(f"{blob.name} has more than one column named {exc}") from None
            except pa.ArrowInvalid as exc:
                raise PipelineConfigError(f"{blob.name} isn't readable as Parquet: {exc}") from exc
            except _OutOfRange as exc:
                raise exc.at(blob.name) from None

    @staticmethod
    def _parquet_rows(f) -> Iterator[dict]:
        import pyarrow.parquet as pq

        file = pq.ParquetFile(f)
        _named_once(file.schema_arrow)
        for batch in file.iter_batches(batch_size=_PARQUET_BATCH_ROWS):
            yield from _as_rows(batch)

    @staticmethod
    def _parquet_chunks(f) -> Iterator:
        import pyarrow.parquet as pq

        file = pq.ParquetFile(f)
        _named_once(file.schema_arrow)
        yield from file.iter_batches(batch_size=_PARQUET_BATCH_ROWS)

    def _is_delta(self, container: str, folder: str) -> bool:
        # Whether the folder is a Delta table; refused when it is inside one (a partition folder),
        # whose Parquet files hold rows the table has since deleted.
        parts = folder.split("/")
        for depth in range(len(parts)):
            above = "/".join(parts[:depth])
            if self._service.has_blobs(container, f"{above}/{_DELTA_LOG}" if above else _DELTA_LOG):
                where = f"the Delta table {above}" if above else f"the Delta table at the top of the {self._top}"
                raise PipelineConfigError(f"{folder} is inside {where}: choose the table's own folder")
        return self._service.has_blobs(container, f"{folder}/{_DELTA_LOG}")

    @abstractmethod
    def _delta_location(self, container: str, folder: str) -> tuple[str, dict]:
        # The table's URI and how delta-rs signs in.
        ...

    def _delta_table(self, container: str, folder: str):
        try:
            from deltalake import DeltaTable
        except ImportError as exc:
            raise PipelineConfigError(
                "Delta support isn't installed: the engine needs its azureblob extra (deltalake)"
            ) from exc
        uri, options = self._delta_location(container, folder)
        return DeltaTable(uri, storage_options=options)

    def _discover_delta(self, container: str, stream: str) -> SourceSchema:
        import pyarrow as pa

        folder = stream.strip("/")
        with _delta_errors(folder, self.store_name):
            table = self._delta_table(container, folder)
            fields = pa.schema(table.schema().to_arrow())
        if VERSION_COLUMN in fields.names:
            raise PipelineConfigError(
                f"{folder} has a column named {VERSION_COLUMN}, which Ferryman adds to every row from a Delta table"
            )
        columns = {field.name: _arrow_type(field.type) for field in fields}
        return SourceSchema(
            stream=stream,
            columns={**columns, VERSION_COLUMN: "bigint"},
            not_null={VERSION_COLUMN},
            # Its own columns that order, never the version, which is the same on every row a run reads.
            cursor_columns=[field.name for field in fields if _orderable(field.type)],
            read_options={"file_format": "delta"},
        )

    def _extract_delta(self, container: str, stream: str, schema: SourceSchema, state: Read | None) -> Iterator[Record]:
        folder = stream.strip("/")
        data_columns = {c: t for c, t in schema.columns.items() if c != VERSION_COLUMN}
        typed = self._copied(data_columns)
        changed = state if isinstance(state, ChangeRead) else None
        cdc = changed is not None
        with _delta_errors(folder, self.store_name):
            table = self._delta_table(container, folder)
            version = table.version()
            batches = None
            if cdc:
                problems = _change_feed_problems(folder, table)
                if problems:
                    raise PipelineConfigError("; ".join(problems))
                place = cast(ChangeRead, changed).checkpoint or {}
                self._table_id = str(table.metadata().id)
                # Another table's version says nothing of this one's changes. A checkpoint from
                # before the id was kept names none.
                same = place.get("table") in (None, self._table_id)
                changes = _changes(
                    table,
                    place.get("version") if same else None,
                    version,
                    cast(ChangeRead, changed).key_columns,
                )
                # No changes to read from: the whole table, which the destination takes as a
                # snapshot, deleting the keys it lacks (as Postgres CDC re-snapshots).
                self._full_snapshot = changes is None
                self._version = version
                if changes is not None:
                    batches = changes.to_batches(max_chunksize=_PARQUET_BATCH_ROWS)
            if batches is None:
                batches = _delta_batches(folder, table, state if isinstance(state, IncrementalRead) else None)
            for batch in batches:
                if self._canceled:
                    raise _Canceled()
                try:
                    listed = _as_rows(batch)
                except _OutOfRange as exc:
                    raise exc.at(f"{folder}, version {version}") from None
                for row in listed:
                    operation = Operation.INSERT if cdc else None
                    row_version = version
                    if cdc and not self._full_snapshot:
                        operation = _CHANGES[row.pop("_change_type")]
                        row_version = row.pop("_commit_version")
                        row.pop("_commit_timestamp")
                    unknown = [c for c in row if c not in data_columns] if self.copied_columns is None else []
                    if unknown:
                        raise PipelineConfigError(
                            f"{folder} has a column its schema didn't when the pipeline read it ({unknown[0]}): "
                            f"read its columns again"
                        )
                    values = {}
                    for column, pg_type in typed.items():
                        try:
                            values[column] = _fit(row.get(column), pg_type)
                        except ValueError:
                            raise PipelineConfigError(
                                f"{folder}, version {row_version}: {column} holds {_kind(row[column])}, which "
                                f"doesn't fit its type {pg_type}: read its columns again"
                            ) from None
                    values[VERSION_COLUMN] = row_version
                    yield Record(
                        stream=stream, data=values, extracted_at=datetime.now(timezone.utc), operation=operation
                    )

    @classmethod
    def row_cap_problem(cls, read_options: dict) -> str | None:
        # Files are listed in (modified, name) order and a capped read stops at a file's end. A
        # Delta table is scanned unordered: ordering it would sort the rest of the table each run.
        if read_options.get("file_format") == "delta":
            return "A Delta table can't be read in capped runs yet: leave Rows per run empty"
        return None

    @classmethod
    def part_problem(cls, read_strategy, read_options: dict) -> str | None:
        if not read_options.get("files_per_run"):
            return None
        if read_options.get("file_format") == "delta":
            return "A Delta table isn't read a number of files at a time: set Files per run to 0"
        if read_strategy != ReadStrategy.INCREMENTAL:
            return (
                f"Files per run caps an INCREMENTAL read; a {read_strategy.value} pipeline reads every file in "
                f"one run: set Files per run to 0"
            )
        return None

    def resume_position(self) -> dict | None:
        return self._resume

    def discovery_checkpoint(self) -> dict | None:
        return self._discovered

    def cdc_prerequisite_problems(self, stream: str) -> list[str]:
        container = self._require_container()
        folder = stream.strip("/")
        if not self._is_delta(container, folder):
            return [f"CDC reads a Delta table's change data feed; {folder} isn't a Delta table"]
        with _delta_errors(folder, self.store_name):
            return _change_feed_problems(folder, self._delta_table(container, folder))

    def extracted_full_snapshot(self) -> bool:
        return self._full_snapshot

    def checkpoint(self) -> dict | None:
        # The version a CDC run read the table or its changes up to; the next reads from after it.
        return None if self._version is None else {"version": self._version, "table": self._table_id}

    def cancel(self) -> None:
        # Seen between chunks of a read, each bounded by the request timeout.
        self._canceled = True

    def close(self) -> None:
        self._service = cast(FileStore, None)


def _later(a: datetime | None, b: datetime) -> datetime:
    return b if a is None or b > a else a


def _watermark_time(value, found: _Found, top: str = "container") -> datetime:
    # A watermark, or a capped run's position, as the executor stored a file's time. One that
    # isn't one is the user's to fix, never retried, and the message goes out in alerts: the
    # value's kind, never the value.
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        place = found.prefix.rstrip("/") or f"the {top}"
        raise PipelineConfigError(
            f"The watermark, {_kind(value)}, isn't a value of {place}'s {MODIFIED_COLUMN}"
        ) from None


def _seen(position: dict | None) -> list[tuple[str, str, datetime]]:
    # The files the last INCREMENTAL run read within _LOOKBACK of the newest one: name, ETag and
    # Last-Modified, from its checkpoint's discovery. None for a first run, a restart or a refill,
    # which read the look-back window again; writes dedup on the key.
    return [
        (name, etag, datetime.fromisoformat(modified)) for name, etag, modified in (position or {}).get("seen") or []
    ]


def _etag(etag: str) -> str:
    # A listing gives a blob's ETag bare, Get Blob Properties in quotes; one file either way.
    return etag.strip('"')


def _nothing() -> None:
    return None


def _download(service: FileStore, container: str, blob: StoredFile, canceled) -> bytes:
    # A file's bytes, whole, on a fetching thread; a chunk at a time, so a cancel stops it.
    body = _Body(service.get(container, blob), canceled, service.reaching)
    try:
        chunks, buffer = [], bytearray(_CHUNK_BYTES)
        while count := body.readinto(buffer):
            chunks.append(bytes(buffer[:count]))
        return b"".join(chunks)
    finally:
        body.close()


def _result(future) -> bytes:
    try:
        return future.result()
    except _Canceled:
        raise RuntimeError("The read was canceled") from None


def _dialect(options: dict) -> dict:
    quote = _QUOTES[options["csv_quote"]]
    choice = options["csv_delimiter"]
    delimiter = options.get("csv_custom_delimiter", "") if choice == "custom" else _DELIMITERS[choice]
    # Checked here as well as in read_schema, whose if/then can't say what a delimiter may be.
    if len(delimiter) != 1 or delimiter in "\r\n" or delimiter == quote:
        raise PipelineConfigError(
            f"The delimiter must be one character, not a line break or the quote character, not {delimiter!r}"
        )
    # Strict: a field that opens with the quote character but isn't quoted (an apostrophe in
    # '90s under single quotes) is refused. Left lenient, the reader ran on to the next quote,
    # across delimiters and lines, and could merge two rows into one with the right field count.
    if quote is None:
        return {"delimiter": delimiter, "quoting": csv.QUOTE_NONE, "strict": True}
    return {"delimiter": delimiter, "quotechar": quote, "strict": True}


def _format_of(name: str) -> str | None:
    if _gzipped(name):
        fmt = _FORMATS.get(posixpath.splitext(name[: -len(".gz")])[1].lower())
        return fmt if fmt in _GZIP_FORMATS else None
    return _FORMATS.get(posixpath.splitext(name)[1].lower())


def _gzipped(name: str) -> bool:
    return name.lower().endswith(".gz")


def _hidden(path: str) -> bool:
    # Spark's and Hadoop's markers and temporary files (_SUCCESS, _temporary/, .part.crc).
    return any(part.startswith(("_", ".")) for part in path.split("/"))


def _in_table(path: str, tables: set[str]) -> bool:
    return any(t == "" or path.startswith(t + "/") for t in tables)


def _folders(parts: list[str]) -> set[str]:
    # A path's folder and every folder above it.
    return {"/".join(parts[: i + 1]) for i in range(len(parts))}


def _orderable(t) -> bool:
    # A type an INCREMENTAL read can follow: one whose values order, and that _cursor_predicate
    # writes as a literal.
    import pyarrow as pa

    return (
        pa.types.is_integer(t)
        or pa.types.is_floating(t)
        or pa.types.is_decimal(t)
        or pa.types.is_date(t)
        or pa.types.is_timestamp(t)
        or pa.types.is_string(t)
        or pa.types.is_large_string(t)
        or pa.types.is_string_view(t)
    )


def _change_feed_problems(folder: str, table) -> list[str]:
    # What keeps delta-rs from reading the table's change data feed correctly, in words.
    config = table.metadata().configuration
    features = set(table.protocol().reader_features or ())
    problems = []
    if config.get("delta.enableChangeDataFeed", "false").lower() != "true":
        problems.append(f"{folder}'s change data feed is off: set delta.enableChangeDataFeed = true on the table")
    if "deletionVectors" in features or config.get("delta.enableDeletionVectors", "false").lower() == "true":
        problems.append(
            f"{folder} has deletion vectors enabled, whose changes deltalake reads wrongly or crashes on "
            f"(delta-io/delta-rs#4946, #4948): read it with FULL_LOAD or INCREMENTAL until a release fixes them"
        )
    if "columnMapping" in features or config.get("delta.columnMapping.mode", "none") != "none":
        problems.append(f"{folder} uses column mapping, whose change data feed deltalake can't read")
    return problems


def _changes(table, since: int | None, version: int, key_columns: list[str] | None = None):
    # The changes after version `since` up to `version`, in the order to apply them: by version,
    # deletes first. All of them are read before any is returned, so a run that finds them gone
    # reads the table whole instead, never half of each. None when they can't be read: no
    # version yet or another table's, one with fewer versions than that, the feed off for part of the
    # range or its log gone (a DeltaError), or a change file vacuumed. An update that changed a
    # row's key deletes the old key (_left_keys).
    import pyarrow as pa
    import pyarrow.compute as pc
    from deltalake.exceptions import DeltaError

    if since is None or since > version:
        return None
    if since == version:
        return pa.table({})
    try:
        changes = pa.table(table.load_cdf(starting_version=since + 1, ending_version=version).read_all())
    except DeltaError as exc:
        if _store_failed(exc):
            raise
        return None
    except Exception as exc:
        if _GONE.search(str(exc)):
            return None
        raise
    # delta-rs gives text as string_view, which pyarrow can't yet filter or sort a table by.
    changes = changes.cast(pa.schema([field.with_type(_plain(field.type)) for field in changes.schema]))
    changes = _left_keys(changes, key_columns)
    # Sorted by a table of its own: the source's may have a column of any name.
    order = pa.table(
        {
            "version": changes.column("_commit_version"),
            "rank": pc.index_in(changes.column("_change_type"), value_set=pa.array(list(_CHANGES))),
        }
    )
    return changes.take(pc.sort_indices(order, sort_keys=[("version", "ascending"), ("rank", "ascending")]))


def _left_keys(changes, key_columns: list[str] | None):
    # The changes less the updates' preimages, which only say what a row was, except for a key an
    # update moved a row off: its postimage holds the new key, and the old one would stay at the
    # destination for good. A preimage whose key no postimage of its version holds left the table
    # in it, so it becomes a delete of that key, applied before the version's upserts. Pairing
    # isn't needed: the key is unique at the source, so no other row of the version had it.
    import pyarrow as pa
    import pyarrow.compute as pc

    kind = changes.column("_change_type")
    rest = changes.filter(pc.not_equal(kind, "update_preimage"))
    if not key_columns or any(k not in changes.column_names for k in key_columns):
        return rest
    names = ["_commit_version", *key_columns]

    def key(row):
        # A struct or list key column comes as a dict or a list, which can't be hashed: compared
        # as its JSON text, keys sorted, as the jsonb column it is read into.
        return tuple(
            json.dumps(row[n], sort_keys=True, default=str) if isinstance(row[n], (dict, list)) else row[n]
            for n in names
        )

    before = changes.filter(pc.equal(kind, "update_preimage"))
    kept = {key(row) for row in changes.filter(pc.equal(kind, "update_postimage")).select(names).to_pylist()}
    gone = [i for i, row in enumerate(before.select(names).to_pylist()) if key(row) not in kept]
    if not gone:
        return rest
    deletes = before.take(gone)
    at = deletes.schema.get_field_index("_change_type")
    deletes = deletes.set_column(
        at, deletes.schema.field(at), pa.array(["delete"] * len(gone), deletes.schema.field(at).type)
    )
    return pa.concat_tables([rest, deletes])


def _plain(t):
    # The type with string_view and binary_view, at any depth, as string and binary.
    import pyarrow as pa

    if pa.types.is_string_view(t):
        return pa.string()
    if pa.types.is_binary_view(t):
        return pa.binary()
    if pa.types.is_struct(t):
        return pa.struct([t.field(i).with_type(_plain(t.field(i).type)) for i in range(t.num_fields)])
    if pa.types.is_map(t):
        return pa.map_(_plain(t.key_type), _plain(t.item_type))
    if pa.types.is_large_list(t):
        return pa.large_list(t.value_field.with_type(_plain(t.value_type)))
    if pa.types.is_list(t) or pa.types.is_list_view(t):
        return pa.list_(t.value_field.with_type(_plain(t.value_type)))
    return t


def _delta_batches(folder: str, table, state: IncrementalRead | None):
    # The table's current rows, or for an INCREMENTAL run with a watermark, those its cursor
    # selects. delta-rs skips the files whose statistics rule them out.
    import pyarrow as pa

    predicate = None
    if state is not None and state.cursor_value is not None:
        predicate = _cursor_predicate(folder, pa.schema(table.schema().to_arrow()), state)
    return pa.RecordBatchReader.from_stream(table.scan(predicate=predicate))


def _cursor_predicate(folder: str, fields, state: IncrementalRead) -> str:
    # The engine's INCREMENTAL rule, c >= w OR c IS NULL (> under APPEND), in delta-rs's SQL. The
    # name is quoted and the watermark written again from its parsed value as a literal of the
    # column's type, so neither reaches the SQL as given.
    import pyarrow as pa

    column, value = state.cursor_column, state.cursor_value
    if column not in fields.names or not _orderable(fields.field(column).type):
        raise PipelineConfigError(f"{folder} has no column {column!r} to read incrementally by")
    t = fields.field(column).type
    try:
        if pa.types.is_timestamp(t):
            literal = f"TIMESTAMP '{datetime.fromisoformat(str(value)).isoformat()}'"
        elif pa.types.is_date(t):
            literal = f"DATE '{date.fromisoformat(str(value)).isoformat()}'"
        elif pa.types.is_decimal(t):
            literal = f"CAST('{Decimal(str(value)):f}' AS DECIMAL({t.precision},{t.scale}))"
        elif pa.types.is_integer(t):
            literal = str(int(value))
        elif pa.types.is_floating(t):
            literal = repr(float(value))
        else:
            literal = "'" + str(value).replace("'", "''") + "'"
    except (ValueError, TypeError, ArithmeticError):
        # The watermark is a row's value, and this message goes out in alerts: its kind, never it.
        raise PipelineConfigError(f"The watermark, {_kind(value)}, isn't a value of {folder}'s {column}") from None
    name = '"' + column.replace('"', '""') + '"'
    return f"{name} {'>=' if state.inclusive else '>'} {literal} OR {name} IS NULL"


@contextmanager
def _delta_errors(folder: str, store: str):
    # delta-rs raises a DeltaError for the table itself (no log, a protocol it can't read),
    # which retrying doesn't change unless the store failed, and an OSError for the connection and Storage's refusals,
    # retried like the other reads'.
    from deltalake.exceptions import DeltaError

    try:
        yield
    except _Canceled:
        raise RuntimeError("The read was canceled") from None
    except DeltaError as exc:
        if _store_failed(exc):
            raise ConnectionError(
                f"Could not read the Delta table {folder} from {store}: {_delta_reason(exc)}"
            ) from exc
        raise PipelineConfigError(f"{folder} isn't readable as a Delta table: {_delta_reason(exc)}") from exc
    except OSError as exc:
        raise ConnectionError(f"Could not read the Delta table {folder} from {store}: {_delta_reason(exc)}") from exc
