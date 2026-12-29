import json
import os
import select
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, cast

import psycopg2
import psycopg2.errors
from psycopg2 import errorcodes, extensions, sql
from psycopg2.extras import (
    REPLICATION_LOGICAL,
    LogicalReplicationConnection,
    register_default_json,
    register_default_jsonb,
)

from ferryman import cloud
from ferryman.connectors.base import (
    AccessCheck,
    BaseSource,
    ChangeRead,
    IncrementalRead,
    JsonText,
    Read,
    ServerText,
    SourceSchema,
    can_be_a_watermark,
)
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, Endpoint, check_endpoint
from ferryman.connectors.json_values import _kind
from ferryman.connectors.pg_schemas import list_schemas, schema_access
from ferryman.connectors.pg_server import check_server, connection_schema
from ferryman.enums import Operation, ReadStrategy
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch, Record

_EXTRACT_ITERSIZE = 1000
# A full read by batches hands over about this much of COPY's text at a time, always whole rows:
# what a worker holds of the read, twice over while Arrow splits it into columns.
_BATCH_BYTES = 8 * 1024 * 1024
# What COPY's text format writes for a character it can't write as itself, less the backslash,
# which goes first and comes back last (_unescaped).
_COPY_ESCAPES = (("\\b", "\b"), ("\\f", "\f"), ("\\n", "\n"), ("\\r", "\r"), ("\\t", "\t"), ("\\v", "\v"))
_BOM = b"\xef\xbb\xbf"
# How a server writes a value as text is its session's choice, which a database or a role may
# have set. A read by batches sets, for its transaction, only the form a record never sees: a
# date's, which psycopg2 asks for as ISO when it connects, so a session it didn't open is the
# only other. An interval's is set for the session as it connects, for records too. Not
# extra_float_digits or bytea_output: a record carries a float, and a bytea inside a composite,
# as that session wrote them, and rows loaded before hold that. A bytea column itself reads
# back from either form as the same bytes.
_SERVER_TEXT = "SET LOCAL DateStyle = 'ISO, YMD'"
# What a change carries is written by the replication connection's own session, which psycopg2
# sets nothing on: in the database's or the role's DateStyle a day could be read as a month, and
# wal2json cuts two characters off a bytea, right only of the hex form's \x.
_CHANGE_TEXT = ("SET DateStyle = 'ISO, YMD'", "SET IntervalStyle = 'postgres'", "SET bytea_output = 'hex'")
_CDC_POLL_TIMEOUT = 1.0
# A batch CDC run streams until it reads back the marker it wrote when it started. The
# deadline only bounds a stream that has gone silent (a huge transaction on another table):
# anything received puts it off, or a transaction that takes longer than this to send would be
# begun again by every run. A run that got further checkpoints what it received and the next
# resumes there; one that got nowhere fails, since the next would get no further.
_CDC_DRAIN_TIMEOUT = 900.0
# A drain's walsender lets go of the slot a moment after the client closes, later still while
# it is decoding a large transaction. The next drain waits this long for it before it reads
# the slot; a slot another reader really holds is still active afterwards, and
# START_REPLICATION fails the run.
_CDC_SLOT_WAIT = 30.0
_CDC_SLOT_POLL = 0.1
_MARKER_PREFIX = "ferryman"
# wal2json (format-version 2) emits one JSON change object per message.
_OP_MAP = {
    "I": Operation.INSERT,
    "U": Operation.UPDATE,
    "D": Operation.DELETE,
    "T": Operation.TRUNCATE,  # carries no columns
}


_INTEGER_TYPES = frozenset({"smallint", "integer", "bigint", "oid"})
_DECIMAL_TYPES = frozenset({"real", "double precision", "numeric"})
_REAL_OID = 700


def _wal2json_name(name: str) -> str:
    # add-tables is a comma-separated list of schema.table patterns; a space, quote, comma,
    # dot, asterisk or backslash inside a name must be backslash-escaped, or wal2json
    # rejects the option and every run fails.
    return "".join("\\" + ch if ch in " ',.*\\" else ch for ch in name)


# int4range, numrange, tsrange, tstzrange, daterange, int8range, and their arrays: the ranges
# psycopg2 has casters for. Another range type, or a multirange, already arrives as text.
_RANGE_OIDS = (3904, 3906, 3908, 3910, 3912, 3926)
_RANGE_ARRAY_OIDS = (3905, 3907, 3909, 3911, 3913, 3927)


def _keep_unrepresentable(base):
    # datetime/date can't hold infinity, a BC year or a year past 9999: psycopg2 maps
    # infinity to 9999-12-31 and raises ValueError on the other two. Leave those as the
    # server's text, which COPY writes verbatim and Postgres parses back exactly.
    def cast(value, cur):
        if value is None:
            return None
        if value in ("infinity", "-infinity") or value.endswith(" BC"):
            return ServerText(value)
        try:
            return base(value, cur)
        except ValueError:
            return ServerText(value)

    return cast


def _register_lossless_types(conn) -> None:
    casters = [
        (extensions.PYDATE, extensions.PYDATEARRAY),
        (extensions.PYDATETIME, extensions.PYDATETIMEARRAY),
        (extensions.PYDATETIMETZ, extensions.PYDATETIMETZARRAY),
    ]
    for base, array in casters:
        scalar = extensions.new_type(base.values, f"DR_{base.name}", _keep_unrepresentable(base))
        extensions.register_type(scalar, conn)
        extensions.register_type(extensions.new_array_type(array.values, f"DR_{array.name}", scalar), conn)
    # timedelta has no months, so '1 mon' came back as '30 days'. Keep the server's text.
    interval = extensions.new_type(
        extensions.PYINTERVAL.values,
        "DR_INTERVAL",
        lambda v, cur: None if v is None else ServerText(v),
    )
    extensions.register_type(interval, conn)
    extensions.register_type(
        extensions.new_array_type(extensions.PYINTERVALARRAY.values, "DR_INTERVALARRAY", interval),
        conn,
    )
    # time stops at 23:59:59.999999, and psycopg2 hands 24:00:00 (a closing hour) over as 00:00:00.
    clock = extensions.new_type(
        extensions.PYTIME.values,
        "DR_TIME",
        lambda v, cur: ServerText(v) if v is not None and v.startswith("24:") else extensions.PYTIME(v, cur),
    )
    extensions.register_type(clock, conn)
    extensions.register_type(extensions.new_array_type(extensions.PYTIMEARRAY.values, "DR_TIMEARRAY", clock), conn)
    # psycopg2 parses a built-in range into a Range, whose str() is Python's rendering: an open
    # bound became the word None, which no range type parses back, and a CDC change carries the
    # server's text, so one column held both. The server's text, for a range and for an array
    # of them whole (its elements' quoting is the server's too).
    ranges = extensions.new_type(
        _RANGE_OIDS + _RANGE_ARRAY_OIDS, "DR_RANGE", lambda v, cur: None if v is None else ServerText(v)
    )
    extensions.register_type(ranges, conn)


def _copied_out(conn, statement: str) -> Iterator[bytes]:
    # What a COPY ... TO STDOUT in text format writes, about _BATCH_BYTES at a time and always
    # whole rows: the format writes a row's own line breaks as escapes, so a row ends at each
    # newline and nowhere else. psycopg2 only pushes a COPY's output, so the statement runs on a
    # thread of its own that writes into a pipe, which holds it back while the run is busy with
    # the rows it has. Whatever the statement raised is raised here, in the reading thread, once
    # the rows before it are handed on; the thread never outlives the read.
    read_end, write_end = os.pipe()
    failed: list[BaseException] = []

    def run() -> None:
        try:
            with os.fdopen(write_end, "wb", buffering=1024 * 1024) as out, conn.cursor() as cur:
                cur.copy_expert(statement, out)
        except BaseException as exc:
            failed.append(exc)

    thread = threading.Thread(target=run, name="dr-copy-out", daemon=True)
    thread.start()
    finished = False
    try:
        with os.fdopen(read_end, "rb") as lines:
            held = b""
            while True:
                more = lines.read(_BATCH_BYTES)
                if not more:
                    break
                held += more
                end = held.rfind(b"\n") + 1
                if end:
                    whole, held = held[:end], held[end:]
                    yield whole
        thread.join()
        finished = True
        if failed:
            raise failed[0]
        if held:
            raise RuntimeError("the source's COPY ended inside a row")
    finally:
        if not finished:
            # The read was left early (the run stopped or failed): the pipe is closed, so the
            # statement's next write fails, and a statement still working on rows it has yet to
            # write is canceled.
            if thread.is_alive():
                conn.cancel()
            thread.join()


# "char", name, text, character and character varying: a str as the server wrote it. And the
# types _register_lossless_types hands on as ServerText whatever the value: an interval, and the
# built-in ranges and their arrays.
_TEXT_OIDS = frozenset({18, 19, 25, 1042, 1043, 1186, *_RANGE_OIDS, *_RANGE_ARRAY_OIDS})


def _read_as_text(cur, kind: int) -> bool:
    # Whether a record carries a value of this type as the server's own text: a type psycopg2
    # has no caster for (an enum, a composite, uuid, money, xml), which it hands on as a str,
    # or one of _TEXT_OIDS. Any other is parsed, and written out again as Python renders it.
    if kind in _TEXT_OIDS:
        return True
    return cur.connection.string_types.get(kind) is None and extensions.string_types.get(kind) is None


def _mark(kinds: dict[str, int], column: str, value: sql.Composable) -> sql.Composable:
    # A watermark, or a capped run's position, as its column compares with it. A real reaches a
    # record as the double nearest its text, which is not the double the server widens it to:
    # compared as that, 0.7 is past the very row it was read from.
    return sql.SQL("CAST({} AS real)").format(value) if kinds.get(column) == _REAL_OID else value


def _where(conditions: list[sql.Composable]) -> sql.Composable:
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions) if conditions else sql.SQL("")


def _read_as_a_list(cur, kind: int) -> bool:
    # Whether psycopg2 hands an array of this type to a record as a list, asked of the caster it
    # would use: an array type it has none for (uuid[]) reaches a record as the server's text,
    # bounds and all.
    caster = cur.connection.string_types.get(kind) or extensions.string_types.get(kind)
    return caster is not None and isinstance(caster("{}", cur), list)


def _as_a_record_reads(column: str) -> sql.Composed:
    # An array of one dimension that doesn't begin at 1 ([0:1]={1,2}) reaches a record as a list
    # (_read_as_a_list), which is written {1,2}: the rows a pipeline loaded before hold that, a key among them. A
    # slice of the whole array is the same elements from 1. One of more dimensions with bounds
    # of its own never reached a record (psycopg2 refuses it), so it is left as it is.
    name = sql.Identifier(column)
    return sql.SQL(
        "CASE WHEN array_ndims({c}) = 1 THEN {c}[array_lower({c}, 1):array_upper({c}, 1)] ELSE {c} END"
    ).format(c=name)


def _as_hex(column: str) -> sql.Composed:
    # A bytea as the server writes it under bytea_output hex, for a session set to write it another way.
    return sql.SQL("E'\\\\x' || encode({c}, 'hex')").format(c=sql.Identifier(column))


def _unescaped(column):
    # A column of COPY's text as the values it stands for. Only a column with a backslash in it
    # has anything to undo. U+0000 holds each doubled backslash's place meanwhile: no value of a
    # PostgreSQL server holds one.
    import pyarrow.compute as pc

    if not pc.any(pc.match_substring(column, "\\"), min_count=0).as_py():
        return column
    column = pc.replace_substring(column, "\\\\", "\x00")
    for written, meant in _COPY_ESCAPES:
        column = pc.replace_substring(column, written, meant)
    return pc.replace_substring(column, "\x00", "\\")


def _text_table(lines: bytes, columns: list[str]):
    # Whole rows of COPY's text as a table of string columns: split at tabs, \N alone a NULL (a
    # value that is those two characters is written \\N), and nothing else read into anything.
    # Every option is set: left to themselves, Arrow's reader takes the words NULL and NaN for
    # NULLs and drops an empty line, which is a row of one empty value.
    import pyarrow as pa
    import pyarrow.csv as pcsv

    # Arrow's reader takes a byte order mark at the start for the file's own and drops it: here
    # it is the first value's.
    if lines.startswith(_BOM):
        lines = _BOM + lines
    table = pcsv.read_csv(
        pa.BufferReader(lines),
        read_options=pcsv.ReadOptions(column_names=columns, block_size=max(len(lines), 1024) + 1),
        parse_options=pcsv.ParseOptions(
            delimiter="\t",
            quote_char=False,
            double_quote=False,
            escape_char=False,
            newlines_in_values=False,
            ignore_empty_lines=False,
        ),
        convert_options=pcsv.ConvertOptions(
            column_types={c: pa.string() for c in columns},
            null_values=["\\N"],
            strings_can_be_null=True,
            quoted_strings_can_be_null=False,
            true_values=[],
            false_values=[],
            timestamp_parsers=[],
        ),
    )
    return pa.table([_unescaped(table.column(c)) for c in columns], names=columns)


def _change_value(column: dict):
    value = column["value"]
    if not isinstance(value, str):
        return value
    kind = column.get("type", "").split("(", 1)[0]
    # wal2json renders json/jsonb as a JSON string holding the document's text.
    if kind in ("json", "jsonb"):
        return JsonText(value)
    # Numerics are requested as strings (numeric-data-types-as-string): as bare JSON numbers
    # json.loads made them floats, losing digits, and NaN/Infinity had no JSON form at all
    # and arrived as null.
    if kind in _INTEGER_TYPES:
        return int(value)
    if kind in _DECIMAL_TYPES:
        return Decimal(value)
    # wal2json writes a bytea's hex without its \x, which as text is another value.
    if kind == "bytea":
        return bytes.fromhex(value.removeprefix("\\x"))
    return value


class PostgresSource(BaseSource):
    name = "postgres"
    display_name = "PostgreSQL"
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CDC]
    database_settings = {"host": None, "port": 5432, "dbname": None}
    namespace_key = "schema"
    namespace_label = "Schema"
    default_namespace = "public"
    cdc_prerequisites = [
        "wal_level = logical on the source server (changing it needs a restart).",
        "The wal2json output plugin, version 2.6 or later, installed on the source server.",
        "From Postgres 16.15, wal2json listed in output_plugin_libraries.",
        "A connection to the primary server, not a read replica.",
        "A source user with the REPLICATION attribute (on Amazon RDS, the rds_replication role).",
        "A table that is not partitioned and that no other table inherits from.",
        "A primary key covered by the table's replica identity.",
        "No virtual generated column (Postgres 18) among the columns copied.",
    ]
    cloud_database = cloud.POSTGRES
    cloud_needs = {
        cloud.AZURE: (
            "SSL mode require or stricter, a host ending in .postgres.database.azure.com, and User "
            "the name the app was given in the database."
        ),
        cloud.AWS: "SSL mode require or stricter, and User a database user granted the rds_iam role.",
    }
    config_schema = connection_schema("Schema to read tables from. Defaults to public.")

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        self._highest: Any = None
        self._schema = "public"
        self._config: Any = None
        self._address: str | None = None
        self._endpoint = cast(Endpoint, None)
        self._last_lsn: Any = None
        self._full_snapshot = False
        self._cdc_key: list[str] | None = None
        self._cdc_columns: list[str] | None = None
        self._resume: dict | None = None

    def _connect_kwargs(self) -> dict:
        c = self._config
        return dict(
            host=c["host"],
            # libpq connects to hostaddr and still checks the TLS certificate against host.
            hostaddr=self._address,
            port=c.get("port", 5432),
            dbname=c["dbname"],
            user=c["user"],
            # A cloud credential's token is the password (Entra and RDS IAM alike).
            password=self.cloud_token or c.get("password"),
            sslmode=c.get("sslmode"),
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        )

    def connect(self, config: dict) -> None:
        self._endpoint = check_endpoint(config["host"], config.get("port", 5432))
        self._address = self._endpoint.address
        self._config = config
        self._schema = config.get("schema") or "public"
        self._conn = psycopg2.connect(**self._connect_kwargs())
        check_server(self._conn, self._endpoint)
        # An interval leaves this source as text on every path, and a database or a role may
        # have set sql_standard, which writes -1 day -2 hours as "-1 2:00:00": a server on the
        # default style reads that back as -1 day +2 hours. Committed: a SET rolls back with
        # its transaction.
        with self._conn.cursor() as cur:
            cur.execute("SET IntervalStyle = 'postgres'")
        self._conn.commit()
        # json/jsonb (and their arrays) come back as the server's JSON text, the same shape
        # the CDC path gets from wal2json, rather than decoded Python objects.
        register_default_json(self._conn, loads=JsonText)
        register_default_jsonb(self._conn, loads=JsonText)
        _register_lossless_types(self._conn)

    def access_checks(self) -> list[AccessCheck]:
        # The schema the connection names, never the default it falls back to: with none named,
        # each pipeline names its own.
        return schema_access(self._conn, self._config.get("schema"), create=False)

    def _locate(self, stream: str) -> tuple[str, str]:
        # A stream is a bare table name in the connection's schema; a dot is part of the
        # name. Splitting "schema.table" broke dotted names and sent the destination's
        # writes into the source's schema name instead of its own configured schema.
        return self._schema, stream

    def list_namespaces(self) -> list[str]:
        return list_schemas(self._conn)

    def list_streams(self) -> list[str]:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW') "
                "ORDER BY table_name",
                (self._schema,),
            )
            streams = [name for (name,) in cur.fetchall()]
        self._conn.rollback()
        return streams

    declares_keys = True

    def discover(self, stream: str) -> SourceSchema:
        schema_name, table = self._locate(stream)
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull "
                "FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s "
                "AND a.attnum > 0 AND NOT a.attisdropped "
                "ORDER BY a.attnum",
                (schema_name, table),
            )
            rows = cur.fetchall()
        columns = {name: dtype for name, dtype, _ in rows}
        not_null = {name for name, _, notnull in rows if notnull}
        return SourceSchema(
            stream=stream,
            columns=columns,
            not_null=not_null,
            primary_key=self._primary_key(schema_name, table),
        )

    def _primary_key(self, schema_name: str, table: str) -> list[str]:
        # The key columns only, in key order: an INCLUDE column sits after indnkeyatts.
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT a.attname "
                "FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord) "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum "
                "WHERE n.nspname = %s AND c.relname = %s AND i.indisprimary "
                "AND k.ord <= i.indnkeyatts "
                "ORDER BY k.ord",
                (schema_name, table),
            )
            key = [name for (name,) in cur.fetchall()]
        self._conn.rollback()
        return key

    def extract(self, stream: str, state: Read | None) -> Iterator[Record]:
        if isinstance(state, ChangeRead):
            yield from self._extract_cdc(stream, state)
        else:
            yield from self._extract_query(stream, state)

    def _yield_rows(self, stream, query, operation, cursor_name, refused=None) -> Iterator[Record]:
        # refused: the error for a watermark, or a capped run's position, whose kind the column
        # can't be compared with, when the query holds one (_check_marks has cast each to its
        # column). Its values are literals, never bound: binding would read a % in a name as its own.
        cur = self._conn.cursor(name=cursor_name)
        cur.itersize = _EXTRACT_ITERSIZE
        try:
            try:
                # A named cursor's execute is its DECLARE, which plans the query: a view's
                # expression Postgres folds while planning fails here, before any row, its
                # message quoting the value. A bound value that cast to its column alone but
                # can't be compared with it (an integer watermark against a column now text)
                # fails here too, the query quoting it.
                cur.execute(query)
            except psycopg2.errors.DataError as exc:
                raise _unreadable(stream, exc) from None
            except (psycopg2.errors.UndefinedFunction, psycopg2.errors.DatatypeMismatch):
                if refused is None:
                    raise
                raise refused from None
            col_names = None
            try:
                for row in cur:
                    if col_names is None:
                        # Named cursors only populate description after the first fetch.
                        col_names = [desc.name for desc in cur.description]
                    yield Record(
                        stream=stream,
                        data=dict(zip(col_names, row)),
                        extracted_at=datetime.now(timezone.utc),
                        operation=operation,
                    )
            except psycopg2.errors.DataError as exc:
                raise _unreadable(stream, exc) from None
        finally:
            cur.close()
            # Ended here, not at close(): left open, the read's transaction held ACCESS SHARE on
            # the source table through the whole destination merge, and an ALTER TABLE waiting
            # behind it queued every query on the table (#259).
            try:
                self._conn.rollback()
            except psycopg2.Error:
                pass

    batch_text = "postgres"

    def extract_batches(self, stream: str, columns: list[str], read: IncrementalRead | None = None) -> Iterator[Batch]:
        # A read as the server's own COPY text: no value becomes a Python object, so none is
        # parsed here and written out again. The columns are named, never `*`: the batch is read
        # by position. An incremental read's rows are those extract() would give for it.
        schema_name, table = self._locate(stream)
        self._highest = None
        conditions: list[sql.Composable] = []
        refused = None
        if read is not None and read.cursor_value is not None:
            refused = _not_a_watermark(read.cursor_value, f"{schema_name}.{table}'s {read.cursor_column}")
            self._check_marks(schema_name, table, [(read.cursor_column, read.cursor_value)], refused)
            kinds = self._kinds(schema_name, table)
            # As _extract_query: NULL never compares past a watermark, and is read again.
            conditions.append(
                sql.SQL("({col} {op} {mark} OR {col} IS NULL)").format(
                    col=sql.Identifier(read.cursor_column),
                    op=sql.SQL(">=") if read.inclusive else sql.SQL(">"),
                    mark=_mark(kinds, read.cursor_column, sql.Literal(read.cursor_value)),
                )
            )
        rows = sql.SQL("FROM {}.{}").format(sql.Identifier(schema_name), sql.Identifier(table))
        try:
            # COPY writes in the client's encoding, which is the database's unless set.
            if self._conn.encoding != "UTF8":
                self._conn.set_client_encoding("UTF8")
            with self._conn.cursor() as cur:
                if read is not None:
                    # One snapshot for the highest cursor value and the rows: a row committed
                    # between the two would be below a watermark it was never read under.
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cur.execute(_SERVER_TEXT)
                cur.execute(
                    "SELECT a.attname, a.atttypid FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid "
                    "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped AND t.typcategory = 'A'",
                    (sql.SQL("{}.{}").format(sql.Identifier(schema_name), sql.Identifier(table)).as_string(cur),),
                )
                arrays = {name for name, kind in cur.fetchall() if _read_as_a_list(cur, kind)}
                # Bytes are handed over as hex whatever the session's bytea_output: a destination
                # that reads them by their form (SQL Server) reads only that one.
                cur.execute("SELECT current_setting('bytea_output')")
                escaped = set()
                if cur.fetchone()[0] != "hex":
                    cur.execute(
                        "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = %s::regclass AND a.attnum > 0 "
                        "AND NOT a.attisdropped AND a.atttypid = 'bytea'::regtype",
                        (sql.SQL("{}.{}").format(sql.Identifier(schema_name), sql.Identifier(table)).as_string(cur),),
                    )
                    escaped = {name for (name,) in cur.fetchall()}
            if read is not None:
                try:
                    self._highest = self._highest_cursor(read.cursor_column, rows, conditions)
                except psycopg2.errors.UndefinedFunction:
                    if refused is not None:
                        raise
                    # A type with no order (json, xml, point). By records its first read passed
                    # and every later one was refused at its watermark.
                    raise PipelineConfigError(
                        f"{schema_name}.{table}'s {read.cursor_column} can't be a cursor column: "
                        "its type has no order, so no read can start after a value of it"
                    ) from None
            statement = sql.SQL("COPY (SELECT {} {}{}) TO STDOUT").format(
                sql.SQL(", ").join(
                    _as_a_record_reads(c) if c in arrays else _as_hex(c) if c in escaped else sql.Identifier(c)
                    for c in columns
                ),
                rows,
                _where(conditions),
            )
            for lines in _copied_out(self._conn, statement.as_string(self._conn)):
                yield Batch(
                    stream=stream,
                    rows=_text_table(lines, columns),
                    extracted_at=datetime.now(timezone.utc),
                    text=self.batch_text,
                )
        except psycopg2.errors.DataError as exc:
            raise _unreadable(stream, exc) from None
        except (psycopg2.errors.UndefinedFunction, psycopg2.errors.DatatypeMismatch):
            # A watermark that cast to its column alone but can't be compared with it.
            if refused is None:
                raise
            raise refused from None
        finally:
            # As _yield_rows: the read's transaction never outlasts the read (#259).
            try:
                self._conn.rollback()
            except psycopg2.Error:
                pass

    def _highest_cursor(self, column: str, rows: sql.Composable, conditions: list[sql.Composable]):
        # The highest cursor value among the rows a read by batches hands over, as a record
        # would carry it, by the column's own order. Never a value that can't be a watermark: an
        # infinite time or number, which would be past every later value, nor a NaN, which a
        # column orders past every number.
        name = sql.Identifier(column)
        query = sql.SQL("SELECT {c} {rows}{where} ORDER BY {c} DESC").format(
            c=name, rows=rows, where=_where([*conditions, sql.SQL("{} IS NOT NULL").format(name)])
        )
        with self._conn.cursor() as cur:
            cur.execute(query + sql.SQL(" LIMIT 1"))
            row = cur.fetchone()
        if row is None:
            return None
        if can_be_a_watermark(row[0]):
            return row[0]
        # Rare: the highest is such a value. The next ones, in order, until one that can.
        with self._conn.cursor(name="dr_highest") as cur:
            cur.itersize = _EXTRACT_ITERSIZE
            cur.execute(query)
            for (value,) in cur:
                if can_be_a_watermark(value):
                    return value
        return None

    def highest_cursor(self):
        return self._highest

    def _kinds(self, schema_name: str, table: str) -> dict[str, int]:
        # Each column's type, a domain's taken back to the type it is over, which is the type
        # psycopg2 is told a value has.
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "WITH RECURSIVE kinds AS ("
                    "SELECT a.attname, a.atttypid AS kind FROM pg_attribute a "
                    "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped "
                    "UNION ALL SELECT k.attname, t.typbasetype FROM kinds k JOIN pg_type t ON t.oid = k.kind "
                    "WHERE t.typtype = 'd') "
                    "SELECT k.attname, k.kind FROM kinds k JOIN pg_type t ON t.oid = k.kind WHERE t.typtype <> 'd'",
                    (schema_name, table),
                )
                return dict(cur.fetchall())
        finally:
            self._conn.rollback()

    def carried_as_text(self, stream: str, columns: list[str]) -> set[str]:
        kinds = self._kinds(*self._locate(stream))
        with self._conn.cursor() as cur:
            return {c for c in columns if c in kinds and _read_as_text(cur, kinds[c])}

    @classmethod
    def row_cap_problem(cls, read_options: dict) -> str | None:
        return None

    def resume_position(self) -> dict | None:
        return self._resume

    def _extract_capped(self, stream: str, state: IncrementalRead) -> Iterator[Record]:
        # At most row_limit rows, in (cursor, key) order with NULL cursors last, where a plain
        # ascending index has them (NULLS FIRST can't use one, and every run would sort the
        # rest of the table): strictly after where the last capped run stopped, else from the
        # watermark. Past every non-NULL cursor come the NULLs, in key order: a query of their own
        # beside the rest's, since `past the mark OR IS NULL` walks the index from its start.
        self._resume = None
        schema_name, table = self._locate(stream)
        cursor = state.cursor_column
        keys = [k for k in state.key_columns or [] if k != cursor]
        c = sql.Identifier(cursor)
        key_list = sql.SQL(", ").join(sql.Identifier(k) for k in keys)
        resume = state.resume
        read_from = resume is not None or state.cursor_value is not None
        kinds = self._kinds(schema_name, table) if read_from else {}

        def marks_of(names: list[str], values: list) -> sql.Composable:
            return sql.SQL(", ").join(_mark(kinds, n, sql.Literal(v)) for n, v in zip(names, values))

        nulls = sql.SQL("{} IS NULL").format(c)
        wheres: list[sql.Composable | None] = [None]
        if resume is None:
            if state.cursor_value is not None:
                operator = sql.SQL(">=") if state.inclusive else sql.SQL(">")
                past = sql.SQL("{} {} {}").format(c, operator, marks_of([cursor], [state.cursor_value]))
                wheres = [past, nulls]
        elif resume["cursor"] is None:
            past = sql.SQL("({}) > ({})").format(key_list, marks_of(keys, resume["key"]))
            wheres = [sql.SQL("{} AND {}").format(nulls, past)]
        else:
            columns = sql.SQL(", ").join(sql.Identifier(n) for n in [cursor, *keys])
            wheres = [
                sql.SQL("({}) > ({})").format(columns, marks_of([cursor, *keys], [resume["cursor"], *resume["key"]])),
                nulls,
            ]
        order = sql.SQL(", ").join([sql.SQL("{} NULLS LAST").format(c)] + [sql.Identifier(k) for k in keys])
        ordered = sql.SQL(" ORDER BY {} LIMIT {}").format(order, sql.Literal(state.row_limit))
        parts = [
            sql.SQL("SELECT {} FROM {}.{}").format(
                self._select_list(), sql.Identifier(schema_name), sql.Identifier(table)
            )
            + _where([where] if where is not None else [])
            + ordered
            for where in wheres
        ]
        query = parts[0]
        if len(parts) > 1:
            # The server merges the two in order, and stops both at the limit.
            query = (
                sql.SQL("SELECT * FROM (")
                + sql.SQL(" UNION ALL ").join(sql.SQL("({})").format(part) for part in parts)
                + sql.SQL(") parts")
                + ordered
            )
        refused: PipelineConfigError | None
        if resume is not None:
            values = [resume["cursor"], *resume["key"]]
            refused = PipelineConfigError(
                f"Where the last capped run stopped ({', '.join(_kind(v) for v in values)}) isn't a value of "
                f"{schema_name}.{table}'s {', '.join([cursor, *keys])}: restart the pipeline from the beginning"
            )
            marks = list(zip([cursor, *keys], values))
        else:
            refused = _not_a_watermark(state.cursor_value, f"{schema_name}.{table}'s {cursor}")
            marks = [(cursor, state.cursor_value)]
        if resume is None and state.cursor_value is None:
            refused = None
        self._check_marks(schema_name, table, marks, refused)
        count, last = 0, None
        for record in self._yield_rows(stream, query, None, "dr_extract", refused):
            count += 1
            last = record.data
            yield record
        self._resume = (
            {"cursor": last[cursor], "key": [last[k] for k in keys]}
            if last is not None and count >= cast(int, state.row_limit)
            else None
        )

    def _check_marks(self, schema_name: str, table: str, marks, refused) -> None:
        # A watermark, or a capped run's position, cast alone to its column's declared type
        # before the read: one the column can no longer take (its type changed since) is the
        # user's to fix, never retried, and Postgres's error quotes it. Apart from the read, so a
        # failure the read meets (a view's cast) is never blamed on it. A type the check can't
        # cast to leaves the read to meet what it meets.
        marks = [(column, value) for column, value in marks if value is not None]
        if not marks or refused is None:
            return
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped",
                (schema_name, table),
            )
            types = dict(cur.fetchall())
            try:
                for column, value in marks:
                    if column in types:
                        cur.execute(sql.SQL("SELECT CAST({} AS {})").format(sql.Literal(value), sql.SQL(types[column])))
            except psycopg2.errors.DataError:
                self._conn.rollback()
                raise refused from None
            except psycopg2.ProgrammingError:
                # A cast Postgres won't attempt (SQLSTATE class 42). Only that: a cancel (the
                # heartbeat's, which comes once) or a lost connection stops the read here.
                self._conn.rollback()

    def _select_list(self) -> sql.Composable:
        # Only the columns the pipeline copies: the rest never leave the database (#210).
        if self.copied_columns is None:
            return sql.SQL("*")
        return sql.SQL(", ").join(sql.Identifier(c) for c in self.copied_columns)

    def _extract_query(self, stream: str, state: IncrementalRead | None) -> Iterator[Record]:
        if state and state.row_limit:
            yield from self._extract_capped(stream, state)
            return
        schema_name, table = self._locate(stream)
        query = sql.SQL("SELECT {} FROM {}.{}").format(
            self._select_list(), sql.Identifier(schema_name), sql.Identifier(table)
        )
        refused = None
        if state and state.cursor_value is not None:
            operator = sql.SQL(">=") if state.inclusive else sql.SQL(">")
            # NULL never compares past a watermark; re-reading such rows is harmless (writes
            # dedup on the PK) and is the only way they ever get synced.
            query = query + sql.SQL(" WHERE ({col} {op} {mark} OR {col} IS NULL)").format(
                col=sql.Identifier(state.cursor_column),
                op=operator,
                mark=_mark(self._kinds(schema_name, table), state.cursor_column, sql.Literal(state.cursor_value)),
            )
            refused = _not_a_watermark(state.cursor_value, f"{schema_name}.{table}'s {state.cursor_column}")
            self._check_marks(schema_name, table, [(state.cursor_column, state.cursor_value)], refused)
        yield from self._yield_rows(stream, query, None, "dr_extract", refused)

    def _snapshot(self, stream: str) -> Iterator[Record]:
        schema_name, table = self._locate(stream)
        query = sql.SQL("SELECT {} FROM {}.{}").format(
            self._select_list(), sql.Identifier(schema_name), sql.Identifier(table)
        )
        # Tagged INSERT so apply_changes upserts the pre-existing rows on the PK.
        yield from self._yield_rows(stream, query, Operation.INSERT, "dr_cdc_snapshot")

    def _extract_cdc(self, stream: str, state: ChangeRead) -> Iterator[Record]:
        schema_name, table = self._locate(stream)
        slot = state.slot
        prior_lsn = state.lsn
        self._cdc_key = state.key_columns
        self._cdc_columns = None

        # Before the slot's position is read: a reader still holding the slot can confirm past
        # the checkpoint as it lets go, and the snapshot decision below must see that.
        self._wait_for_slot(slot)
        # As _CHANGE_TEXT: a bytea inside a composite is text to the snapshot too, and a row's key
        # must be the same text from either. Committed: a SET rolls back with its transaction.
        with self._conn.cursor() as cur:
            cur.execute("SET bytea_output = 'hex'")
        self._conn.commit()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT (pg_current_wal_lsn() - '0/0'::pg_lsn)::bigint, s.slot_name IS NOT NULL, "
                "(s.confirmed_flush_lsn - '0/0'::pg_lsn)::bigint, "
                # A column of Postgres 13's: NULL from an earlier one, through the row's JSON.
                "coalesce(to_jsonb(s) ->> 'wal_status' = 'lost', false) "
                "FROM (SELECT 1) one LEFT JOIN pg_replication_slots s ON s.slot_name = %s",
                (slot,),
            )
            log_end, slot_exists, confirmed, lost = cur.fetchone()
        self._conn.rollback()

        # Idle for as long as a first snapshot takes, which a firewall between forgets and a server
        # may end: probed every minute, and never opened after it, when a cloud credential's
        # token may have expired.
        repl = psycopg2.connect(
            connection_factory=LogicalReplicationConnection,
            keepalives_idle=60,
            keepalives_interval=10,
            keepalives_count=6,
            **self._connect_kwargs(),
        )
        # A second connection to the checked address is not thereby to the checked server.
        check_server(repl, self._endpoint, replication=True)
        try:
            rcur = repl.cursor()
            for setting in _CHANGE_TEXT:
                rcur.execute(setting)
            if self._conn.server_version >= 140000:
                rcur.execute("SET idle_session_timeout = 0")
            # A slot the server has given up on (max_slot_wal_keep_size) never streams again, and a
            # position past the end of the server's log is another server's (the database was
            # moved or restored). A slot told it delivers nothing until the log grows past it.
            if lost or (confirmed is not None and confirmed > log_end):
                rcur.drop_replication_slot(slot)
                slot_exists, confirmed = False, None
            if not slot_exists:
                rcur.create_replication_slot(slot, slot_type=REPLICATION_LOGICAL, output_plugin="wal2json")
            # Bootstrap: no prior checkpoint => snapshot the pre-existing rows (op=INSERT)
            # before streaming. Taken after slot creation, so as-of >= the slot's
            # consistent point; the [consistent_point, snapshot] overlap with the stream
            # is replayed but idempotent on the PK. Keyed off prior_lsn (not slot
            # existence), so a bootstrap that failed before applying re-snapshots on retry.
            # Snapshot whenever the slot can't replay from the checkpoint, not only on the
            # first run: a missing slot (failover, a manual drop, Ferryman's own cleanup after
            # the pipeline left CDC) is recreated at "now", and a slot confirmed past the
            # checkpoint has discarded what lies between, and a checkpoint past the end of the
            # log is another server's. Streaming alone would silently skip that gap;
            # extracted_full_snapshot() lets the destination drop keys deleted in it.
            self._full_snapshot = (
                prior_lsn is None
                or not slot_exists
                or prior_lsn > log_end
                or (confirmed is not None and confirmed > prior_lsn)
            )
            # A checkpoint the slot can't replay from says nothing of this log: the stream begins
            # where the slot does, and that checkpoint is never confirmed or saved again.
            resume_lsn = 0 if self._full_snapshot else cast(int, prior_lsn)
            if self._full_snapshot:
                yield from self._snapshot(stream)
            # Non-transactional, so it is decoded where it sits in the WAL rather than at a
            # commit: once it comes back through the slot, every transaction that committed
            # before it has been delivered. pg_current_wal_lsn() can't serve as the stop point
            # because nothing tells the reader when decoding has actually passed it.
            marker = f"{slot}:{uuid.uuid4().hex}"
            with self._conn.cursor() as cur:
                cur.execute("SELECT pg_logical_emit_message(false, %s, %s)", (_MARKER_PREFIX, marker))
            self._conn.commit()
            # Server-side table filter: wal2json only decodes the configured table,
            # not every table's WAL. _parse_change still filters as a correctness backstop.
            rcur.start_replication(
                slot_name=slot,
                decode=True,
                start_lsn=resume_lsn,
                options={
                    "format-version": "2",
                    "add-tables": f"{_wal2json_name(schema_name)}.{_wal2json_name(table)}",
                    "numeric-data-types-as-string": "true",
                },
            )
            # Confirm everything through the last applied LSN AFTER the stream is
            # started, so the slot's confirmed_flush advances and WAL ≤ resume_lsn is
            # released. (Sent before start_replication it silently does nothing.)
            if resume_lsn:
                rcur.send_feedback(flush_lsn=resume_lsn, force=True)
            # Changes arrive in commit order, so any position received (a message's
            # data_start, or a keepalive's wal_end) is a safe resume point: every transaction
            # committing before it has already been delivered. Only those are checkpointed.
            began = reached = max(resume_lsn, confirmed or 0)
            deadline = time.monotonic() + _CDC_DRAIN_TIMEOUT
            while True:
                msg = rcur.read_message()
                if msg is not None or rcur.wal_end > reached:
                    deadline = time.monotonic() + _CDC_DRAIN_TIMEOUT
                elif time.monotonic() >= deadline:
                    if reached == began and not self._full_snapshot:
                        raise RuntimeError(
                            f"The source sent no change for {int(_CDC_DRAIN_TIMEOUT // 60)} minutes, and the run got no "
                            f"further than the last one. The server is probably still decoding one very large "
                            f"transaction"
                        )
                    break
                if msg is None:
                    reached = max(reached, rcur.wal_end)
                    select.select([repl], [], [], _CDC_POLL_TIMEOUT)
                    continue
                reached = max(reached, msg.data_start)
                change = json.loads(msg.payload)
                if (
                    change.get("action") == "M"
                    and change.get("prefix") == _MARKER_PREFIX
                    and change.get("content") == marker
                ):
                    break
                yield from self._parse_change(change, stream, schema_name, table)
            self._last_lsn = reached
        finally:
            repl.close()

    def _wait_for_slot(self, slot: str) -> None:
        deadline = time.monotonic() + _CDC_SLOT_WAIT
        while True:
            with self._conn.cursor() as cur:
                cur.execute("SELECT active FROM pg_replication_slots WHERE slot_name = %s", (slot,))
                row = cur.fetchone()
            self._conn.rollback()
            if row is None or not row[0] or time.monotonic() >= deadline:
                return
            time.sleep(_CDC_SLOT_POLL)

    def _parse_change(self, obj, stream, schema_name, table) -> list[Record]:
        action = obj.get("action")
        if action not in _OP_MAP:  # B / C / M wrappers
            return []
        if obj.get("schema") != schema_name or obj.get("table") != table:
            return []
        now = datetime.now(timezone.utc)

        def values(cols):
            return {c["name"]: _change_value(c) for c in (cols or [])}

        # DELETE carries the old key in "identity"; I/U carry new values in "columns".
        if action == "D":
            return [Record(stream, values(obj.get("identity")), now, Operation.DELETE)]
        data = values(obj.get("columns"))
        records = []
        if action == "U":
            # An UPDATE carries "identity" (the old replica-identity values) when the key
            # changed, and always under REPLICA IDENTITY FULL. If the old key differs from the
            # new row, the row left that key; without a DELETE for it the old key's row stays
            # in the final table. The key is the pipeline's (state.key_columns), which every
            # write dedups on: under FULL "identity" is the whole old row, and comparing all
            # of it staged a DELETE and asked the source for its columns on every UPDATE
            # (#260). Without the key, or with one "identity" doesn't hold, any column counts.
            old = values(obj.get("identity"))
            key = self._cdc_key if self._cdc_key and set(self._cdc_key) <= old.keys() else list(old)
            key_changed = any(data.get(k) != old[k] for k in key)
            if key_changed:
                records.append(Record(stream, old, now, Operation.DELETE))
            if old:
                self._fill_unchanged_columns(schema_name, table, data, old, key_changed)
        records.append(Record(stream, data, now, _OP_MAP[action]))
        return records

    def _fill_unchanged_columns(self, schema_name, table, data, old, key_changed) -> None:
        # wal2json omits an unchanged TOASTed value from an UPDATE, and the destination can
        # only recover it from the final row at the same key. A key change moves the row, so
        # there is none and the column was written as NULL (the run still SUCCEEDED).
        # An omitted column is unchanged by definition, so any value for it is the right one:
        # under REPLICA IDENTITY FULL the old row in "identity" carries it; with the default
        # identity only the old key is logged, so a key change reads the row from the source.
        for name, value in old.items():
            data.setdefault(name, value)
        if not key_changed:
            return
        table_ident = sql.Identifier(schema_name, table)
        try:
            with self._conn.cursor() as cur:
                # Asked once a run: a column added mid-run is in the change's own "columns".
                if self._cdc_columns is None:
                    cur.execute(sql.SQL("SELECT * FROM {} LIMIT 0").format(table_ident))
                    self._cdc_columns = [d.name for d in cur.description]
                columns = self._cdc_columns
                if not set(columns) - data.keys() or set(old) >= set(columns):
                    return
                where = sql.SQL(" AND ").join(
                    sql.SQL("{} = {}").format(sql.Identifier(k), sql.Literal(data[k])) for k in old
                )
                cur.execute(sql.SQL("SELECT * FROM {} WHERE {} LIMIT 1").format(table_ident, where))
                row = cur.fetchone()
                # The row's own columns, not the run's list: they may have changed since.
                found = [d.name for d in cur.description]
            if row is not None:
                for name, value in zip(found, row):
                    data.setdefault(name, value)
        finally:
            self._conn.rollback()

    def unique_keys(self, stream: str) -> list[list[str]] | None:
        schema_name, table = self._locate(stream)
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT c.relkind FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s",
                (schema_name, table),
            )
            row = cur.fetchone()
            if row is None or row[0] not in ("r", "p"):
                # missing / view / matview / foreign table — can't structurally verify.
                self._conn.rollback()
                return None
            # Plain unique indexes only: indpred excludes partial, indexprs excludes
            # expression indexes (neither guarantees whole-column uniqueness), and
            # indisvalid/indisready exclude the INVALID index a failed CREATE UNIQUE INDEX
            # CONCURRENTLY leaves behind over duplicate rows. Key columns only (up to
            # indnkeyatts): INCLUDE columns aren't part of what the index makes unique.
            cur.execute(
                "SELECT array_agg(a.attname::text ORDER BY k.ord) "
                "FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_class ic ON ic.oid = i.indexrelid "
                "CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord) "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum "
                "WHERE n.nspname = %s AND c.relname = %s "
                "AND i.indisunique AND i.indisvalid AND i.indisready "
                "AND i.indpred IS NULL AND i.indexprs IS NULL "
                "AND k.ord <= i.indnkeyatts "
                "GROUP BY i.indexrelid, i.indisprimary, ic.relname "
                "ORDER BY i.indisprimary DESC, ic.relname",
                (schema_name, table),
            )
            found = [list(cols) for (cols,) in cur.fetchall()]
        self._conn.rollback()
        return found

    def cdc_prerequisite_problems(self, stream: str) -> list[str]:
        with self._conn.cursor() as cur:
            # output_plugin_libraries only exists from Postgres 16.15; missing_ok gives NULL. A user
            # who may not read it is refused by the server, so it isn't asked: a slot it stops
            # says so itself.
            cur.execute(
                "SELECT current_setting('wal_level'), "
                "CASE WHEN pg_has_role(current_user, 'pg_read_all_settings', 'member') "
                "THEN current_setting('output_plugin_libraries', true) END, "
                # On Amazon RDS nobody holds the attribute: members of rds_replication may replicate.
                "(SELECT rolreplication OR rolsuper OR EXISTS (SELECT 1 FROM pg_roles g "
                "WHERE g.rolname = 'rds_replication' AND pg_has_role(current_user, g.oid, 'member')) "
                "FROM pg_roles WHERE rolname = current_user), pg_is_in_recovery()"
            )
            wal_level, plugins, can_replicate, replica = cur.fetchone()
            schema_name, table = self._locate(stream)
            cur.execute(
                "SELECT c.oid, c.relkind = 'p', EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhparent = c.oid) "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s",
                (schema_name, table),
            )
            oid, partitioned, has_children = cur.fetchone() or (None, False, False)
            virtual = []
            if self._conn.server_version >= 180000:
                cur.execute(
                    "SELECT attname FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped "
                    "AND attgenerated = 'v' ORDER BY attnum",
                    (oid,),
                )
                virtual = [name for (name,) in cur.fetchall()]
        self._conn.rollback()
        if self.copied_columns is not None:
            virtual = [c for c in virtual if c in self.copied_columns]
        problems = []
        if replica:
            problems.append("the source is a read replica, which CDC can't read; connect to the primary server")
        if wal_level != "logical":
            problems.append(
                f"wal_level is {wal_level!r} on the source; CDC needs 'logical' (set it and restart the server)"
            )
        if plugins is not None and "wal2json" not in [p.strip() for p in plugins.split(",")]:
            problems.append(
                "output_plugin_libraries on the source does not include wal2json; add it and reload the configuration"
            )
        if not can_replicate:
            problems.append(
                "the source user needs the REPLICATION attribute for CDC (on Amazon RDS, the rds_replication role)"
            )
        if partitioned or has_children:
            # The log names the table that holds the row, so none of its changes name this one.
            parts = "partitions" if partitioned else "the tables that inherit from it"
            problems.append(
                f"{stream} keeps rows in {parts}, whose changes the log records under their own names; "
                "read it with FULL_LOAD or INCREMENTAL, or give each of those tables a CDC pipeline"
            )
        if virtual:
            problems.append(
                f"the log doesn't hold the values of virtual generated columns ({', '.join(virtual)}); leave them "
                "out of the columns the pipeline copies, or make them STORED"
            )
        return problems

    def replica_identity_columns(self, stream: str) -> set[str] | None:
        schema_name, table = self._locate(stream)
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT c.oid, c.relreplident, c.relkind FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relname = %s",
                (schema_name, table),
            )
            row = cur.fetchone()
            if row is None or row[2] not in ("r", "p"):
                self._conn.rollback()
                return None
            oid, identity, _ = row
            if identity == "n":
                columns = set()
            elif identity == "f":
                cur.execute(
                    "SELECT attname FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped",
                    (oid,),
                )
                columns = {name for (name,) in cur.fetchall()}
            else:
                # 'd' (default) is the primary key, empty without one or with a deferrable one,
                # which the server never logs; 'i' is the index chosen with REPLICA IDENTITY
                # USING INDEX. Either logs its key columns only, never its INCLUDE columns.
                index = "i.indisprimary" if identity == "d" else "i.indisreplident"
                cur.execute(
                    "SELECT a.attname FROM pg_index i "
                    "CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, ord) "
                    "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
                    f"WHERE i.indrelid = %s AND {index} AND i.indimmediate AND k.ord <= i.indnkeyatts",
                    (oid,),
                )
                columns = {name for (name,) in cur.fetchall()}
        self._conn.rollback()
        return columns

    def drop_slots(self, pipeline_id_hexes: list[str]) -> dict[str, str]:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT slot_name, active FROM pg_replication_slots WHERE slot_name = ANY(%s)",
                ([f"dr_slot_{h}" for h in pipeline_id_hexes],),
            )
            found = cur.fetchall()
        self._conn.rollback()
        left = {}
        for slot, active in found:
            pid = slot[len("dr_slot_") :]
            if active:
                # A live consumer: dropping it would fail, and cut off whatever is reading it.
                left[pid] = "it is in use"
                continue
            try:
                with self._conn.cursor() as cur:
                    cur.execute("SELECT pg_drop_replication_slot(%s)", (slot,))
                self._conn.commit()
            except Exception as exc:
                # Raced to active, or insufficient privilege; a later run's cleanup tries again.
                # Or another cleanup dropped it first, which is no leftover.
                self._conn.rollback()
                with self._conn.cursor() as cur:
                    cur.execute("SELECT 1 FROM pg_replication_slots WHERE slot_name = %s", (slot,))
                    still_there = cur.fetchone() is not None
                self._conn.rollback()
                if still_there:
                    left[pid] = (str(exc).strip() or type(exc).__name__).splitlines()[0]
        return left

    def extracted_full_snapshot(self) -> bool:
        return self._full_snapshot

    def checkpoint(self) -> dict | None:
        if self._last_lsn is None:
            return None
        return {"lsn": self._last_lsn}

    def cancel(self) -> None:
        # libpq sends the cancel on a connection of its own, so this is safe from another
        # thread; the blocked query raises QueryCanceledError. A CDC drain reads its stream on
        # a separate replication connection and is bounded by its own deadline instead.
        conn = self._conn
        if conn is not None:
            conn.cancel()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


def _unreadable(stream: str, exc) -> PipelineConfigError:
    # The source's own query failed on a value it holds (a view's cast): Postgres's message
    # quotes it. The condition and where, never the value; no retry changes it.
    try:
        condition = errorcodes.lookup(exc.pgcode).lower().replace("_", " ")
    except KeyError:
        condition = "a value it can't read"
    return PipelineConfigError(
        f"Reading {stream} failed on a value it holds: {condition} (SQLSTATE {exc.pgcode}). Correct the row, or "
        "the view's definition, at the source"
    )


def _not_a_watermark(value, place: str) -> PipelineConfigError:
    # The value's kind, never the value: the message goes out in alerts.
    return PipelineConfigError(f"The watermark, {_kind(value)}, isn't a value of {place}")
