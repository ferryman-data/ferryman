import dataclasses
import functools
import hashlib
import io
import itertools
import json
import logging
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, cast

import psycopg2
import psycopg2.errors
from psycopg2 import errors, sql
from psycopg2.extras import Range

from ferryman import cloud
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
    BaseDestination,
    CatalogColumn,
    JsonText,
    SchemaChanges,
    SourceSchema,
    TableDescription,
    WriteResult,
    changes_applied,
    data_loss,
    kept_mark,
    kept_name,
    marks_rows,
    merged,
    refuse_empty_snapshot,
    refuse_lineage_type,
    refuse_rebuild,
    removes_rows,
)
from ferryman.connectors.column_type import INTEGERS, parse
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, check_endpoint
from ferryman.connectors.pg_schemas import MAX_IDENTIFIER_BYTES, create_schema, list_schemas, schema_access
from ferryman.connectors.pg_server import check_server, connection_schema
from ferryman.enums import DataLossKind, DeleteStrategy, ParameterType, SchemaChangeKind, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value, render
from ferryman.records import Batch, Record

log = logging.getLogger(__name__)

_STAGING_META = ("_dr_extracted_at",)
# Curated metadata column propagated into the final table (the extraction timestamp,
# sourced from staging's _dr_extracted_at). Exposed to downstream consumers, so it does
# NOT use the _dr_ prefix — which is why a source column of this name is rejected.
_CURATED_TS = "_extracted_at"

# Curated soft-delete marker. NULL means the row is live; a timestamp is when Ferryman
# observed it missing from a snapshot. Like _extracted_at it is exposed to downstream
# consumers, so it is not _dr_-prefixed and a source column of this name is rejected.
_CURATED_DELETED = "_deleted_at"

# The lineage columns a pipeline may choose (#451), with their types: the run that last wrote the
# row (the control plane's run id, a uuid) and when it was first inserted.
_LINEAGE_TYPES = {RUN_ID: "uuid", FIRST_SEEN_AT: "timestamptz"}
# The same types as format_type names them, which is how a table's columns are read.
_LINEAGE_HELD = {RUN_ID: "uuid", FIRST_SEEN_AT: "timestamp with time zone"}

# What converting a column in place may fail with, the table left as it was: a value that doesn't
# convert, or no cast between the two types.
_NOT_CONVERTIBLE = (errors.DataError, errors.CannotCoerce, errors.DatatypeMismatch, errors.UndefinedFunction)

_BUILTIN_BASE = {
    "smallint",
    "integer",
    "bigint",
    "numeric",
    "decimal",
    "real",
    "double precision",
    "boolean",
    "text",
    "character varying",
    "character",
    "bpchar",
    "date",
    "time",
    "time with time zone",
    "time without time zone",
    "timestamp",
    "timestamp with time zone",
    "timestamp without time zone",
    "uuid",
    "json",
    "jsonb",
    "bytea",
    "inet",
    "cidr",
    "macaddr",
    "interval",
}


def _staging_lock_key(schema: str, staging_table: str) -> int:
    digest = hashlib.blake2b(f"{schema}.{staging_table}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _unique_index_name(table: str) -> str:
    # Postgres cuts identifiers to 63 bytes: for a long table `<table>_dr_uk` became the
    # table's own name (or another table's), so it is shortened with a hash of the table.
    name = f"{table}_dr_uk"
    if len(name.encode()) <= 63:
        return name
    suffix = f"_{hashlib.blake2b(table.encode(), digest_size=4).hexdigest()}_dr_uk"
    head = table.encode()[: 63 - len(suffix.encode())].decode(errors="ignore")
    return head + suffix


def _kept_name(column: str, taken: set[str], day: date | None = None) -> str:
    # The column cut (on a character) to fit Postgres's 63 bytes.
    def cut(column: str, tail: str) -> str:
        return column.encode()[: MAX_IDENTIFIER_BYTES - len(tail.encode())].decode("utf-8", "ignore")

    return kept_name(column, taken, cut, day=day)


def _ddl_type(type_str: str) -> str:
    # Built-in types (and arrays of them) are emitted verbatim, preserving
    # length/precision. Anything else (enum/domain/composite/custom) is stored as text.
    # The string comes from the source and goes into DDL as SQL, so the whole of it has to be
    # a type and nothing more (column_type.parse names only text in a built-in type's shape): a
    # check of the name alone let the rest carry statements.
    return type_str if parse(type_str).spelled in _BUILTIN_BASE else "text"


def _held(type_str: str) -> str:
    # A source type as Postgres holds it: a time or timestamp with more fractional digits than
    # its 6 (SQL Server's 7) is the type with its default, 6. Declared as written, Postgres cut
    # the precision with a warning and every run found it narrower and altered it again.
    digits = parse(type_str).fraction
    if digits is None or digits <= 6:
        return type_str
    return re.sub(r" ?\(\d+\)", "", type_str, count=1)


_INT_DIGITS = {"smallint": 5, "integer": 10, "bigint": 19}


def _widening_alter_keeps_values(current: str, target: str) -> bool:
    # A widening that is safe to leave alone isn't always safe to ALTER: converting into
    # character(n) space-pads every existing value, so only a char source may become one.
    padded = ("character", "bpchar")
    return not (parse(target).name in padded and parse(current).name not in padded)


def _is_widening(current: str, target: str) -> bool:
    # Array type changes aren't auto-widened (no implicit element cast); an unchanged
    # array type is already handled by the equality check before this is called.
    c, t = parse(current), parse(target)
    if c.array or t.array:
        return False
    char = ("character", "bpchar", "character varying")
    if t.named("text") and c.kind(*char):
        return True
    if c.kind(*char) and t.kind(*char):
        if t.length is None:
            return True
        if c.length is None:
            return False
        return t.length >= c.length
    if c.integer and t.integer:
        return INTEGERS.index(t.name) > INTEGERS.index(c.name)
    if c.integer and t.numeric:
        # numeric(p,s) holds p-s integer digits; a bounded target must hold the integer
        # type's full range (bigint into numeric(10,2) overflowed on values past 99,999,999).
        declared = t.decimal
        if declared is None:
            return True
        return declared[0] - declared[1] >= _INT_DIGITS[c.name]
    if c.numeric and t.numeric:
        held, declared = c.decimal, t.decimal
        if declared is None:
            return True  # unbounded target holds anything
        if held is None:
            return False  # bounded target can't be guaranteed to hold an unbounded source
        # Safe iff neither integer-digit capacity (p - s) nor scale shrinks.
        return declared[0] - declared[1] >= held[0] - held[1] and declared[1] >= held[1]
    if c.named("real") and t.named("double precision"):
        return True
    # timestamp(p)/time(p), each only with its time zone clause spelled out, as format_type
    # writes them. No precision means 6.
    if (c.timestamp or c.time) and c.zone is not None and (c.name, c.zone) == (t.name, t.zone):
        return (t.fraction or 0) >= (c.fraction or 0)
    return False


def _without_row_values[**P, R](write: Callable[P, R]) -> Callable[P, R]:
    # A write into the final table. A constraint's refusal holds the row in its DETAIL, a value
    # that doesn't fit is quoted, and a trigger may put any of them anywhere, under any SQLSTATE:
    # each would become the run's error and its alert. So none of the server's words are kept. An
    # error with a CONTEXT came from a function, such as a trigger's; any other kind (a missing
    # column, a lost connection) speaks of the statement, never of a row.
    @functools.wraps(write)
    def told(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return write(*args, **kwargs)
        except psycopg2.Error as exc:
            if not (isinstance(exc, (psycopg2.IntegrityError, psycopg2.DataError)) or exc.diag.context):
                raise
            refused = exc
        # Past the handler, so that nothing raised from here on has the refusal as its context,
        # which a traceback prints.
        destination = cast("PostgresDestination", args[0])
        by = destination._refused_by(refused, cast(str, kwargs.get("stream", args[2] if len(args) > 2 else None)))
        raise RuntimeError(
            f"The destination refused a row: {by} ({type(refused).__name__}, SQLSTATE {refused.pgcode}). The row's "
            f"values aren't shown; the database's own log may hold them."
        )

    return told


def _copy_failed_column(exc, staging_table: str, columns: list[str]) -> str | None:
    # The column a COPY failed on, read only from its CONTEXT's header ("COPY <table>, line 3,
    # column n: <value>"), never from the value after it, which may hold text like a column's.
    # None, for the caller's message that names no column, when the header isn't that shape or
    # more than one column fits it: a name may itself hold ": " (columns `n` and `n: "1x` both fit
    # `column n: "1x: bad"`), and a guess could name the wrong column and type.
    context = getattr(getattr(exc, "diag", None), "context", None) or ""
    header = re.match(rf"COPY {re.escape(staging_table)}, line \d+, column ", context)
    if header is None:
        return None
    rest = context[header.end() :]
    named = [c for c in columns if rest.startswith(f"{c}: ") or rest.rstrip() == c]
    return named[0] if len(named) == 1 else None


class _CopyLineReader:
    # Adapts an iterator of COPY text lines into the read(size) interface copy_expert
    # pulls from, so a batch is serialized lazily instead of buffered whole.
    def __init__(self, lines):
        self._lines = lines
        self._buf = ""

    def read(self, size=-1):
        if size is None or size < 0:
            chunk = self._buf + "".join(self._lines)
            self._buf = ""
            return chunk
        while len(self._buf) < size:
            try:
                self._buf += next(self._lines)
            except StopIteration:
                break
        chunk, self._buf = self._buf[:size], self._buf[size:]
        return chunk


def _as_a_record_lands(rows, types: dict[str, str], text: str):
    # A batch of a SQL Server's text (AzureSqlSource._as_text) or a MySQL server's (MySqlSource),
    # each column made the text this server reads as the value write_staging writes for a
    # record. Of either: bytes as the hex literal; U+0000 dropped from text, as _escape drops it.
    # Of SQL Server's: a time's seventh fractional digit cut, where the server would round it
    # and a record's value was cut (_held). Of MySQL's: a TIMESTAMP said to be in UTC, as its
    # record is, where the server would read it in its own session's zone. Every other form is
    # read as it is: 1 and 0 as a boolean, a float with its exponent.
    import pyarrow.compute as pc

    for i, name in enumerate(rows.column_names):
        column = rows.column(i)
        match types.get(name), text:
            case "timestamp without time zone", "sqlserver":
                column = pc.utf8_slice_codeunits(column, 0, 26)
            case "time without time zone", "sqlserver":
                column = pc.utf8_slice_codeunits(column, 0, 15)
            case "timestamp with time zone", "sqlserver":
                column = pc.replace_substring_regex(column, r"^(.{26})\d( .*)$", r"\1\2")
            case "timestamp with time zone", "mysql":
                column = pc.binary_join_element_wise(column, "+00", "")
            case "bytea", _:
                column = pc.binary_join_element_wise("\\x", column, "")
            case "text" | "character varying" | "character", _:
                if pc.any(pc.match_substring(column, "\x00"), min_count=0).as_py():
                    column = pc.replace_substring(column, "\x00", "")
            case _:
                continue
        rows = rows.set_column(i, name, column)
    return rows


def _without_nul(value):
    # Postgres text and jsonb cannot hold U+0000, and COPY aborts the whole load on it (a
    # retry then hits the same row). SQL Server strings can contain it; it is dropped.
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_without_nul(k): _without_nul(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_nul(v) for v in value]
    return value


def _escape(s: str) -> str:
    # COPY text-format field escaping. Backslash first so the escapes we add aren't
    # re-escaped.
    return s.replace("\x00", "").replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _array_element_text(el) -> str:
    if isinstance(el, (bytes, memoryview)):
        return "\\x" + bytes(el).hex()
    if isinstance(el, (datetime, date, time)):
        return el.isoformat()
    return str(el)


def _in_json(value) -> str:
    return "\\x" + bytes(value).hex() if isinstance(value, (bytes, bytearray, memoryview)) else str(value)


def _array_literal(value) -> str:
    parts = []
    for el in value:
        if el is None:
            parts.append("NULL")
        elif isinstance(el, (list, tuple)):
            parts.append(_array_literal(el))
        elif isinstance(el, bool):
            parts.append("true" if el else "false")
        elif isinstance(el, (int, float, Decimal)):
            parts.append(str(el))
        else:
            s = _array_element_text(el).replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'"{s}"')
    return "{" + ",".join(parts) + "}"


def _copy_field(value, kind: str) -> str:
    # Serialize one value to a COPY text-format field. `kind` (array/json/scalar) only
    # disambiguates Python list/dict — every other type is driven by its Python type.
    if value is None:
        return "\\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, (bytes, memoryview)):
        return _escape("\\x" + bytes(value).hex())
    if isinstance(value, JsonText):
        return _escape(value)
    if kind == "json":
        return _escape(json.dumps(_without_nul(value), default=_in_json))
    if kind == "array" and isinstance(value, (list, tuple)):
        return _escape(_array_literal(value))
    if isinstance(value, (datetime, date, time)):
        return _escape(value.isoformat())
    if isinstance(value, (dict, list)):
        return _escape(json.dumps(_without_nul(value), default=_in_json))
    if isinstance(value, Range):
        # Its str() is Python's rendering ("[1, None)"), which no range type parses back: a
        # source hands over the server's text (ServerText), never the object (#326).
        raise TypeError("a range must be staged as its source's text, not as a psycopg2 Range")
    return _escape(str(value))


# The Catalog shows a type by the short name Postgres takes for it (varchar(20), timestamptz), not
# the SQL-standard one format_type prints; a one-word name stays as it is. Display only: the
# engine's own types (SourceSchema, the DDL) keep the long names.
_SHORT_TYPES = [
    (re.compile(r"^character varying\b"), "varchar"),
    (re.compile(r"^character\b"), "char"),
    (re.compile(r"^bit varying\b"), "varbit"),
    (re.compile(r"^double precision\b"), "float8"),
    (re.compile(r"^timestamp(\(\d+\))? with time zone\b"), r"timestamptz\1"),
    (re.compile(r"^timestamp(\(\d+\))? without time zone\b"), r"timestamp\1"),
    (re.compile(r"^time(\(\d+\))? with time zone\b"), r"timetz\1"),
    (re.compile(r"^time(\(\d+\))? without time zone\b"), r"time\1"),
]


def _short_type(name: str) -> str:
    for long, short in _SHORT_TYPES:
        if long.match(name):
            return long.sub(short, name, count=1)
    return name


def _sql_error(exc: psycopg2.Error) -> str:
    # The server's own words for a SQL step's error, on one line first (what a list shows), then
    # its detail and hint.
    diag = exc.diag
    first = diag.message_primary or str(exc).strip() or type(exc).__name__
    if exc.pgcode:
        first = f"{first} (SQLSTATE {exc.pgcode})"
    more = [
        f"{label}: {text}" for label, text in (("Detail", diag.message_detail), ("Hint", diag.message_hint)) if text
    ]
    return "\n".join([first, *more])


# How a SQL step's text reads a parameter (#582): the session setting run_sql set, as its type.
# The setting's name is dollar-quoted, so the expression holds no quote of either kind: inside a
# string an author wrongly put around it, it is that string's characters.
_PARAMETER_TYPES = {
    ParameterType.TEXT: "text",
    ParameterType.INTEGER: "bigint",
    ParameterType.NUMBER: "numeric",
    ParameterType.DATE: "date",
    ParameterType.TIMESTAMP: "timestamptz",
    ParameterType.BOOLEAN: "boolean",
}


def _read_parameter(number: int, kind: ParameterType) -> str:
    return f"(current_setting($fm$ferryman.p{number}$fm$)::{_PARAMETER_TYPES[kind]})"


def _null_parameter(kind: ParameterType) -> str:
    return f"(NULL::{_PARAMETER_TYPES[kind]})"


class PostgresDestination(BaseDestination):
    name = "postgres"
    display_name = "PostgreSQL"
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE]
    database_settings = {"host": None, "port": 5432, "dbname": None}
    namespace_key = "schema"
    namespace_label = "Schema"
    default_namespace = "public"
    namespace_creatable = True
    max_name_bytes = MAX_IDENTIFIER_BYTES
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
        },
        "additionalProperties": False,
    }
    cloud_database = cloud.POSTGRES
    cloud_needs = {
        cloud.AZURE: (
            "SSL mode require or stricter, a host ending in .postgres.database.azure.com, and User "
            "the name the app was given in the database."
        ),
        cloud.AWS: "SSL mode require or stricter, and User a database user granted the rds_iam role.",
    }
    config_schema = connection_schema("Schema to write tables into. Defaults to public.")

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        self._schema = "public"
        self._control_plane = False

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # A time or timestamp keeps 6 fractional digits (_held); a numeric, any.
        return [
            data_loss(name, DataLossKind.FRACTION_CUT, src_type, _held(src_type), name in key)
            for name, src_type in columns.items()
            if _held(src_type) != src_type
        ]

    def connect(self, config: dict) -> None:
        self._open(config, namespaces_only=False)

    def connect_for_namespaces(self, config: dict) -> None:
        # Listing and creating schemas cannot write into Ferryman's own tables, so the schema
        # they would default to is not refused here: choosing another one starts with this. The
        # instance has no schema, so every write method fails closed.
        self._open(config, namespaces_only=True)

    def _open(self, config: dict, namespaces_only: bool) -> None:
        endpoint = check_endpoint(config["host"], config.get("port", 5432), destination=True)
        self._schema = cast(str, None) if namespaces_only else config.get("schema") or "public"
        # As the connection names it: none, when it leaves the schema to each pipeline.
        self._named_schema = config.get("schema")
        self._conn = psycopg2.connect(
            host=config["host"],
            # libpq connects to hostaddr and still checks the TLS certificate against host.
            hostaddr=endpoint.address,
            port=config.get("port", 5432),
            dbname=config["dbname"],
            user=config["user"],
            # As PostgresSource: a cloud credential's token is the password.
            password=self.cloud_token or config.get("password"),
            sslmode=config.get("sslmode"),
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            # COPY's text is read in the client's encoding, which is the database's own unless
            # given: Latin-1, or none at all for a character it lacks.
            client_encoding="UTF8",
        )
        endpoint = check_server(self._conn, endpoint, destination=True)
        self._control_plane = endpoint.control_plane
        if endpoint.control_plane and not namespaces_only:
            self._refuse_ferrymans_own_schema()

    def access_checks(self) -> list[AccessCheck]:
        return schema_access(self._conn, self._named_schema, create=True)

    def _refuse_ferrymans_own_schema(self) -> None:
        # Allowed onto the control-plane server, a destination must still not write where
        # Ferryman's tables live (wherever alembic_version is): schema public + stream
        # "users" under REPLACE would truncate Ferryman's users, MERGE would overwrite
        # secrets or pipeline_runs.
        with self._conn.cursor() as cur:
            cur.execute("SELECT to_regclass(format('%%I.alembic_version', %s::text))", (self._schema,))
            (owned,) = cur.fetchone()
        self._conn.rollback()
        if owned is not None:
            self._conn.close()
            raise PipelineConfigError(
                f"schema {self._schema!r} holds Ferryman's own tables; a destination on the "
                f"control-plane database must use another schema"
            )

    def list_namespaces(self) -> list[str]:
        return list_schemas(self._conn)

    def describe_table(self, namespace: str, table: str) -> TableDescription | None:
        self._refuse_catalog_of_ferryman(namespace)
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    # A partitioned table holds no rows itself: its bytes are its partitions'
                    # (pg_partition_tree lists nothing for a table that isn't partitioned).
                    "SELECT c.oid, CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END, "
                    "CASE WHEN c.relkind = 'p' THEN (SELECT sum(pg_total_relation_size(p.relid))::bigint "
                    "FROM pg_partition_tree(c.oid) p) ELSE pg_total_relation_size(c.oid) END "
                    "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p')",
                    (namespace, table),
                )
                found = cur.fetchone()
                if found is None:
                    return None
                oid, rows, size = found
                # A column of a NOT NULL domain refuses nulls though its own attnotnull is false.
                cur.execute(
                    "SELECT a.attname, format_type(a.atttypid, a.atttypmod), "
                    "NOT (a.attnotnull OR (t.typtype = 'd' AND t.typnotnull)) "
                    "FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid "
                    "WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum",
                    (oid,),
                )
                columns = [CatalogColumn(name=n, type=_short_type(t), nullable=null) for n, t, null in cur.fetchall()]
                cur.execute(
                    # The key columns only, in key order: an INCLUDE column sits after indnkeyatts.
                    "SELECT a.attname FROM pg_index i "
                    "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                    "AND a.attnum = ANY ((i.indkey::int2[])[0:i.indnkeyatts - 1]) "
                    "WHERE i.indrelid = %s AND i.indisprimary "
                    "ORDER BY array_position(i.indkey::int2[], a.attnum)",
                    (oid,),
                )
                key = [name for (name,) in cur.fetchall()]
                if not key:
                    # No primary key, but the key a pipeline dedups on: Ferryman's own unique
                    # index, made for a table that existed or whose key an edit replaced.
                    cur.execute(
                        "SELECT a.attname FROM pg_index i "
                        "JOIN pg_class ic ON ic.oid = i.indexrelid "
                        "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                        "AND a.attnum = ANY ((i.indkey::int2[])[0:i.indnkeyatts - 1]) "
                        "WHERE i.indrelid = %s AND ic.relname = %s AND i.indisunique AND i.indisvalid "
                        "ORDER BY array_position(i.indkey::int2[], a.attnum)",
                        (oid, _unique_index_name(table)),
                    )
                    key = [name for (name,) in cur.fetchall()]
        finally:
            self._conn.rollback()
        return TableDescription(columns=columns, key=key, rows=rows, bytes=size)

    def _refuse_catalog_of_ferryman(self, schema: str) -> None:
        # On the control-plane server, the catalog never shows where Ferryman's own tables live,
        # names included: the same schema a destination may not write to.
        if not self._control_plane:
            return
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT to_regclass(format('%%I.alembic_version', %s::text))", (schema,))
                (owned,) = cur.fetchone()
        finally:
            self._conn.rollback()
        if owned is not None:
            raise PipelineConfigError(f"schema {schema!r} holds Ferryman's own tables")

    def create_namespace(self, name: str) -> None:
        create_schema(self._conn, name)

    def _locate(self, stream: str) -> tuple[str, str]:
        # A stream is a bare table name in the connection's schema; a dot is part of the
        # name. Splitting "schema.table" broke dotted names and sent the destination's
        # writes into the source's schema name instead of its own configured schema.
        self._require_schema()
        return self._schema, stream

    def _require_schema(self) -> None:
        if self._schema is None:
            raise PipelineConfigError("This connection is for namespace operations only; connect normally to write")

    def _staging_ident(self, staging_table: str):
        self._require_schema()
        return sql.Identifier(self._schema, staging_table)

    def _business_defs(self, schema: SourceSchema, not_null=frozenset()):
        defs = []
        for name, dtype in schema.columns.items():
            nn = sql.SQL(" NOT NULL") if name in not_null else sql.SQL("")
            defs.append(sql.SQL("{} {}{}").format(sql.Identifier(name), sql.SQL(_ddl_type(dtype)), nn))
        return defs

    def _final_not_null(self, cur, schema: str, table: str) -> set[str]:
        cur.execute(
            "SELECT a.attname FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s "
            "AND a.attnum > 0 AND NOT a.attisdropped AND a.attnotnull",
            (schema, table),
        )
        return {name for (name,) in cur.fetchall()}

    def _final_columns(self, cur, schema: str, table: str) -> dict[str, str]:
        # A table's or a partitioned table's columns: a view, an index or a type of the same
        # name has columns in pg_attribute too, and is nothing a run can write.
        cur.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod) "
            "FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND c.relkind IN ('r', 'p') "
            "AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum",
            (schema, table),
        )
        return {name: dtype for name, dtype in cur.fetchall()}

    def _refuse_another_kind(self, cur, schema: str, table: str) -> None:
        # The name is taken by something that isn't a table. Postgres keeps tables, views,
        # indexes, sequences and composite types under one set of names.
        cur.execute(
            "SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND c.relkind NOT IN ('r', 'p')",
            (schema, table),
        )
        found = cur.fetchone()
        if found:
            kind = {
                "v": "a view",
                "m": "a materialized view",
                "i": "an index",
                "I": "an index",
                "S": "a sequence",
                "c": "a type",
                "f": "a foreign table",
            }.get(found[0], "not a table")
            raise PipelineConfigError(f"{schema}.{table} is {kind}: name another destination table")

    def _identity_columns(self, cur, schema: str, table: str) -> set[str]:
        cur.execute(
            "SELECT a.attname FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s "
            "AND a.attnum > 0 AND NOT a.attisdropped AND a.attidentity <> ''",
            (schema, table),
        )
        return {name for (name,) in cur.fetchall()}

    def _refuse_values_of_its_own(self, cur, schema: str, table: str, copied, pk_cols: list[str]) -> None:
        # A key the table numbers itself takes the source's values (OVERRIDING SYSTEM VALUE); no
        # update ever writes a column GENERATED ALWAYS, and nothing writes a computed one.
        cur.execute(
            "SELECT a.attname, a.attgenerated::text FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass(format('%%I.%%I', %s::text, %s::text)) AND a.attnum > 0 "
            "AND NOT a.attisdropped AND (a.attidentity = 'a' OR a.attgenerated <> '') ORDER BY a.attnum",
            (schema, table),
        )
        for name, computed in cur.fetchall():
            if name in copied and (computed or name not in pk_cols):
                raise PipelineConfigError(
                    f"{schema}.{table}.{name} is generated by the database "
                    f"({'from other columns' if computed else 'GENERATED ALWAYS AS IDENTITY'}), which won't let the "
                    f"source's values be written there. Leave the column out of the pipeline, or make it an ordinary "
                    f"column"
                )

    def _has_unique_on(self, cur, schema: str, table: str, pk_cols: list[str]) -> bool:
        # Only an index ON CONFLICT (pk) can infer: unique, valid, not partial, no
        # expressions, and not a deferrable constraint's, which it refuses as an arbiter. Comparing key columns only (the first indnkeyatts), so INCLUDE columns
        # don't hide a usable index. A partial index used to pass, no index got created, and
        # every merge failed.
        cur.execute(
            "SELECT array_agg(a.attname) "
            "FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = c.oid "
            "AND a.attnum = ANY((i.indkey::int2[])[0:i.indnkeyatts - 1]) "
            "WHERE n.nspname = %s AND c.relname = %s AND i.indisunique "
            "AND i.indisvalid AND i.indisready AND i.indimmediate "
            "AND i.indpred IS NULL AND i.indexprs IS NULL "
            "GROUP BY i.indexrelid",
            (schema, table),
        )
        target = sorted(pk_cols)
        return any(sorted(cols) == target for (cols,) in cur.fetchall())

    def _refuse_deferrable_key(self, cur, schema: str, table: str, pk_cols: list[str]) -> None:
        # ON CONFLICT refuses the statement when a deferrable constraint's index is on the
        # key's columns, whatever other index is: a second, plain index doesn't help.
        cur.execute(
            "SELECT con.conname, array_agg(a.attname) "
            "FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "JOIN pg_constraint con ON con.conindid = i.indexrelid AND con.conrelid = c.oid "
            "JOIN pg_attribute a ON a.attrelid = c.oid "
            "AND a.attnum = ANY((i.indkey::int2[])[0:i.indnkeyatts - 1]) "
            "WHERE n.nspname = %s AND c.relname = %s AND i.indisunique AND NOT i.indimmediate "
            "GROUP BY con.conname",
            (schema, table),
        )
        target = sorted(pk_cols)
        for constraint, cols in cur.fetchall():
            if sorted(cols) == target:
                raise PipelineConfigError(
                    f"{schema}.{table}'s constraint {constraint} is DEFERRABLE, and rows can't be "
                    f"merged on a deferrable key: make it NOT DEFERRABLE"
                )

    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
        type_change: TypeChangePolicy = TypeChangePolicy.STOP,
    ) -> SchemaChanges:
        # A column is data only if it does not start with `_dr_`, so such a source column
        # would be created but never populated or merged (or collide with a staging column).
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
        current_schema = dataclasses.replace(
            current_schema, columns={name: _held(t) for name, t in current_schema.columns.items()}
        )
        final_schema, final_table = self._locate(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        # Staging stays fully nullable — CDC DELETE rows stage PK-only with the rest NULL.
        # NOT NULL is mirrored only onto the final table.
        staging_defs = self._business_defs(current_schema) + [
            sql.SQL("_dr_extracted_at timestamptz"),
            sql.SQL("_dr_operation text"),
            # Columns an event did not carry (wal2json omits unchanged TOASTed values from an
            # UPDATE; a DELETE carries only its key). NULL when the row is complete.
            sql.SQL("_dr_absent text[]"),
            sql.SQL("_dr_seq bigint GENERATED ALWAYS AS IDENTITY"),
        ]
        pk_idents = sql.SQL(", ").join(sql.Identifier(c) for c in primary_key_columns)

        with self._conn.cursor() as cur:
            # Staging is per pipeline, not per run: a second run of the same pipeline would
            # DROP this run's half-loaded table, and the merge would then treat the remaining
            # partial set as the whole snapshot. The session-level lock lasts until close(),
            # so it covers write_staging and the merge, and a dead worker's lock goes with its
            # connection.
            cur.execute(
                "SELECT pg_try_advisory_lock(%s)",
                (_staging_lock_key(self._schema, staging_table),),
            )
            if not cur.fetchone()[0]:
                self._conn.rollback()
                raise RuntimeError(f"{self._schema}.{staging_table} is held by another run of this pipeline")
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(self._staging_ident(staging_table)))
            cur.execute(
                sql.SQL("CREATE TABLE {} ({})").format(
                    self._staging_ident(staging_table), sql.SQL(", ").join(staging_defs)
                )
            )

            existing = self._final_columns(cur, final_schema, final_table)
            if not existing:
                self._refuse_another_kind(cur, final_schema, final_table)
                final_defs = self._business_defs(current_schema, current_schema.not_null) + [
                    sql.SQL("{} timestamptz NOT NULL DEFAULT now()").format(sql.Identifier(_CURATED_TS)),
                ]
                if _CURATED_DELETED in self.curated_columns:
                    # Neither NOT NULL nor defaulted: NULL is what marks a row as live.
                    final_defs.append(sql.SQL("{} timestamptz").format(sql.Identifier(_CURATED_DELETED)))
                final_defs += [
                    sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
                    for name, kind in _LINEAGE_TYPES.items()
                    if name in self.curated_columns
                ]
                pk_clause = sql.SQL(", PRIMARY KEY ({})").format(pk_idents) if primary_key_columns else sql.SQL("")
                try:
                    cur.execute(
                        sql.SQL("CREATE TABLE {} ({}{})").format(final_ident, sql.SQL(", ").join(final_defs), pk_clause)
                    )
                except errors.DuplicateObject:
                    # An enum or a domain of the name: not a relation, so not found above, but a
                    # table's row type needs the same name.
                    raise PipelineConfigError(
                        f"{final_schema}.{final_table} is a type: name another destination table"
                    ) from None
                changes = SchemaChanges()
            else:
                changes = self._reconcile_final(
                    cur,
                    final_schema,
                    final_table,
                    current_schema,
                    existing,
                    primary_key_columns,
                    type_change,
                )
        self._conn.commit()
        return changes

    def _reconcile_final(self, cur, schema, table, source_schema, existing, pk_cols, type_change):
        final_ident = sql.Identifier(schema, table)
        changes: list[dict] = []
        # Columns new to the table this run: their existing rows have no value, so NOT NULL isn't
        # mirrored onto them.
        added: set[str] = set()
        # Every column name the table has or this run gives it, so that two rebuilt columns
        # whose long names share a beginning never get one kept name, and none takes the name
        # of a source column the loop has yet to add.
        taken = set(existing) | set(source_schema.columns) | set(CURATED)

        self._refuse_values_of_its_own(cur, schema, table, source_schema.columns, pk_cols)

        # Curated extraction-timestamp column — add to a pre-existing table if absent
        # (nullable; historical rows have no value).
        if _CURATED_TS not in existing:
            cur.execute(
                sql.SQL("ALTER TABLE {} ADD COLUMN {} timestamptz").format(final_ident, sql.Identifier(_CURATED_TS))
            )
        # Only for a pipeline that soft-deletes (#450), and the lineage columns it chose (#451),
        # NULL in the rows already there; one the table already has is kept.
        for name, kind in {_CURATED_DELETED: "timestamptz", **_LINEAGE_TYPES}.items():
            if name in self.curated_columns and name in existing and name in _LINEAGE_HELD:
                refuse_lineage_type(f"{schema}.{table}", name, existing[name], _LINEAGE_HELD[name])
            if name in self.curated_columns and name not in existing:
                cur.execute(
                    sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(final_ident, sql.Identifier(name), sql.SQL(kind))
                )

        # Before the columns: NOT NULL can't be dropped from a column the old key still holds.
        replaced = self._replace_conflicting_key(cur, schema, table, pk_cols, source_schema)
        if replaced:
            changes.append(replaced)
        self._drop_stale_key_index(cur, schema, table, pk_cols)

        # Reconcile columns first, so a PK column the existing table lacks is added
        # before the unique index below references it.
        for name, src_type in source_schema.columns.items():
            target = _ddl_type(src_type)
            if name not in existing:
                cur.execute(
                    sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(
                        final_ident, sql.Identifier(name), sql.SQL(target)
                    )
                )
                changes.append({"column": name, "change": SchemaChangeKind.ADDED.value, "to": target})
                added.add(name)
                taken.add(name)
            elif existing[name] != target:
                if _is_widening(existing[name], target) and _widening_alter_keeps_values(existing[name], target):
                    self._refuse_dependent(cur, schema, table, name, existing[name], target)
                    refused = None
                    try:
                        cur.execute(
                            sql.SQL("ALTER TABLE {} ALTER COLUMN {} TYPE {}").format(
                                final_ident, sql.Identifier(name), sql.SQL(target)
                            )
                        )
                    except (
                        errors.FeatureNotSupported,
                        errors.InvalidTableDefinition,
                        errors.InvalidObjectDefinition,
                    ) as exc:
                        refused = exc.diag.message_primary
                    if refused is not None:
                        raise PipelineConfigError(
                            f"{schema}.{table}.{name} is {existing[name]} and the source now sends {target}, and the "
                            f"database refused to change the column: {refused}. Change what depends on the column, "
                            f"then run the pipeline again."
                        )
                    changes.append(
                        {"column": name, "change": SchemaChangeKind.WIDENED.value, "from": existing[name], "to": target}
                    )
                elif _is_widening(target, existing[name]):
                    # Destination column is already wider than the source — it can hold
                    # the source's values; leave it as-is.
                    pass
                else:
                    changes.append(
                        self._rebuild_column(cur, schema, table, name, existing, target, pk_cols, type_change, taken)
                    )
                    if changes[-1]["change"] == SchemaChangeKind.KEPT_AS.value:
                        added.add(name)
                        taken.add(changes[-1]["kept_as"])

        # Mirror NOT NULL on columns present in both. PK columns are skipped — their
        # nullability is owned by the key. Added columns stay nullable (existing rows
        # have no value), so they're excluded via `name in existing`.
        existing_nn = self._final_not_null(cur, schema, table)
        for name in source_schema.columns:
            if name in pk_cols or name not in existing or name in added:
                continue
            src_nn = name in source_schema.not_null
            dst_nn = name in existing_nn
            if src_nn and not dst_nn:
                cur.execute(
                    sql.SQL("SELECT 1 FROM {} WHERE {} IS NULL LIMIT 1").format(final_ident, sql.Identifier(name))
                )
                if cur.fetchone() is not None:
                    # Rows not read since it was empty, a column copied again (#210) or one the
                    # source tightened: it stays nullable until a read fills them, and a later run
                    # sets it.
                    continue
                cur.execute(
                    sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET NOT NULL").format(final_ident, sql.Identifier(name))
                )
                changes.append({"column": name, "change": SchemaChangeKind.NOT_NULL_SET.value})
            elif dst_nn and not src_nn:
                cur.execute(
                    sql.SQL("ALTER TABLE {} ALTER COLUMN {} DROP NOT NULL").format(final_ident, sql.Identifier(name))
                )
                changes.append({"column": name, "change": SchemaChangeKind.NOT_NULL_DROPPED.value})
        # Columns are never dropped, but one the source no longer sends must accept NULL:
        # otherwise every insert fails on it, forever. The curated columns are Ferryman's, and
        # an identity column fills itself: its NOT NULL can't be dropped, and needn't be.
        identity = self._identity_columns(cur, schema, table)
        for name in existing_nn - set(source_schema.columns) - set(pk_cols) - identity:
            # Ferryman's own two keep theirs; a lineage name may be a source column's (review of #453).
            if name in ALWAYS_CURATED:
                continue
            cur.execute(
                sql.SQL("ALTER TABLE {} ALTER COLUMN {} DROP NOT NULL").format(final_ident, sql.Identifier(name))
            )

        marks = self._marks(cur, schema, table)
        refill = [c for c in source_schema.columns if (marks.get(c) or "").startswith(REFILLING)]
        columns_now = self._final_columns(cur, schema, table)
        not_in_source = [
            c
            for c in columns_now
            if c not in source_schema.columns and c not in CURATED and not (marks.get(c) or "").startswith(KEPT)
        ]
        self._refuse_deferrable_key(cur, schema, table, pk_cols)
        if pk_cols and not self._has_unique_on(cur, schema, table, pk_cols):
            index_name = _unique_index_name(table)
            self._free_index_name(cur, schema, table, index_name)
            try:
                cur.execute(
                    sql.SQL("CREATE UNIQUE INDEX {} ON {} ({})").format(
                        sql.Identifier(index_name),
                        final_ident,
                        sql.SQL(", ").join(sql.Identifier(c) for c in pk_cols),
                    )
                )
            except errors.UniqueViolation:
                raise PipelineConfigError(
                    f"Final table {schema}.{table} has duplicate primary keys; "
                    f"cannot create the unique index required for MERGE/CDC"
                ) from None
            except errors.FeatureNotSupported:
                # A partitioned table takes a unique index only on columns that include its
                # partition key.
                raise PipelineConfigError(
                    f"{schema}.{table} can't have a unique index on {', '.join(pk_cols)}: a "
                    f"partitioned table's key must include the columns it is partitioned by"
                ) from None
        return SchemaChanges(
            changes=changes,
            refill=refill,
            not_in_source=not_in_source,
            not_written=self.not_written(columns_now, source_schema.columns),
        )

    def _replace_conflicting_key(self, cur, schema, table, pk_cols, source_schema) -> dict | None:
        # A table made with the pipeline's earlier key keeps its PRIMARY KEY after the key is
        # edited, and that one rejects rows the new key allows: every merge then failed on it and
        # was retried (#133). It goes when it can reject such rows: when its columns don't include
        # all the new key's, or when one of them left the key and must now take NULL (nullable at
        # the source, or gone from it), which a PRIMARY KEY column never does. The unique index on
        # the new key is made below, in the same transaction. The final table is Ferryman's, but
        # something else may depend on its key.
        if not pk_cols:
            return None
        cur.execute(
            "SELECT con.conname, array_agg(a.attname ORDER BY k.ord) "
            "FROM pg_constraint con "
            "JOIN pg_class c ON c.oid = con.conrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum "
            "WHERE n.nspname = %s AND c.relname = %s AND con.contype = 'p' "
            "GROUP BY con.conname",
            (schema, table),
        )
        row = cur.fetchone()
        if row is None:
            return None
        name, old_cols = row
        loosened = [
            c
            for c in old_cols
            if c not in pk_cols and (c not in source_schema.columns or c not in source_schema.not_null)
        ]
        if set(pk_cols) <= set(old_cols) and not loosened:
            return None
        cur.execute("SAVEPOINT dr_key")
        try:
            cur.execute(
                sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(sql.Identifier(schema, table), sql.Identifier(name))
            )
        except errors.DependentObjectsStillExist:
            cur.execute("ROLLBACK TO SAVEPOINT dr_key")
            raise PipelineConfigError(
                f"{schema}.{table}'s primary key ({', '.join(old_cols)}) rejects rows the pipeline's key "
                f"({', '.join(pk_cols)}) allows, and something depends on it (a foreign key), so Ferryman "
                f"won't drop it. Drop or change that primary key yourself, then run the pipeline again."
            ) from None
        cur.execute("RELEASE SAVEPOINT dr_key")
        return {
            "column": ", ".join(pk_cols),
            "change": SchemaChangeKind.KEY_REPLACED.value,
            "from": ", ".join(old_cols),
            "to": ", ".join(pk_cols),
        }

    def _drop_stale_key_index(self, cur, schema, table, pk_cols) -> None:
        # Ferryman's unique index from an earlier key keeps enforcing that key: with the key
        # changed from (id, region) to (id) and back, the old primary key covered the key again,
        # nothing was made, and the (id) index went on refusing rows sharing an id. Below, the
        # index on the key is made again if nothing else holds it.
        if not pk_cols:
            return
        index = _unique_index_name(table)
        cur.execute(
            "SELECT array_agg(a.attname) FROM pg_index i "
            "JOIN pg_class ic ON ic.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = ic.relnamespace "
            "JOIN pg_attribute a ON a.attrelid = i.indrelid "
            "AND a.attnum = ANY((i.indkey::int2[])[0:i.indnkeyatts - 1]) "
            "WHERE n.nspname = %s AND ic.relname = %s "
            "AND i.indrelid = to_regclass(format('%%I.%%I', %s::text, %s::text))",
            (schema, index, schema, table),
        )
        cols = cur.fetchone()[0]
        if cols is None or sorted(cols) == sorted(pk_cols):
            return
        cur.execute("SAVEPOINT dr_key_index")
        try:
            cur.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(schema, index)))
        except errors.DependentObjectsStillExist:
            cur.execute("ROLLBACK TO SAVEPOINT dr_key_index")
            raise PipelineConfigError(
                f"{schema}.{index}, Ferryman's unique index on an earlier key ({', '.join(cols)}), rejects "
                f"rows the pipeline's key ({', '.join(pk_cols)}) allows, and something depends on it (a "
                f"foreign key), so Ferryman won't drop it. Drop or change it yourself, then run the "
                f"pipeline again."
            ) from None
        cur.execute("RELEASE SAVEPOINT dr_key_index")

    def _refuse_null_keys(self, cur, schema, table, staging_ident, pk_cols) -> None:
        # Asked whatever the table's key columns are. One that is NOT NULL would refuse the row
        # itself, in words that hold all the row's values. One that is not (the unique index on an
        # edited key) takes any number of NULLs and ON CONFLICT never matches them: a row with no
        # key (from a view, whose key pre-flight can only trust) was inserted again on every run.
        # Rows already in the table, as in a key column added to it, are left alone.
        if not pk_cols:
            return
        cur.execute(
            sql.SQL("SELECT {} FROM {} WHERE ({}) AND _dr_operation IS DISTINCT FROM 'TRUNCATE' LIMIT 1").format(
                sql.SQL(", ").join(sql.SQL("{} IS NULL").format(sql.Identifier(c)) for c in pk_cols),
                staging_ident,
                sql.SQL(" OR ").join(sql.SQL("{} IS NULL").format(sql.Identifier(c)) for c in pk_cols),
            )
        )
        row = cur.fetchone()
        if row is not None:
            empty = [c for c, is_null in zip(pk_cols, row) if is_null]
            raise PipelineConfigError(
                f"A row has no value in {', '.join(empty)}, part of the pipeline's key, so it can't be told "
                f"apart from other rows in {schema}.{table}. Fill the key at the source, or choose other "
                f"key columns, then run the pipeline again."
            )

    def _rebuild_column(self, cur, schema, table, name, existing, target, pk_cols, type_change, taken):
        current = existing[name]
        refuse_rebuild(f"{schema}.{table}.{name}", current, target, type_change, name in pk_cols)
        self._refuse_dependent(cur, schema, table, name, current, target)
        final_ident = sql.Identifier(schema, table)
        # Converted in place only when no stored value changes: every value must convert and
        # convert back to itself (1.50 into an integer is 2, '007' is 7). Padding into char(n)
        # is the one change a round trip can't see, since converting back trims it.
        if _widening_alter_keeps_values(current, target):
            cur.execute("SAVEPOINT dr_convert")
            try:
                # A timestamp becoming timestamptz is read as UTC, not as the server's own zone.
                cur.execute("SET LOCAL TimeZone = 'UTC'")
                cur.execute(
                    sql.SQL(
                        "SELECT 1 FROM {t} WHERE {c} IS NOT NULL AND ({c}::{to})::{back} IS DISTINCT FROM {c} LIMIT 1"
                    ).format(t=final_ident, c=sql.Identifier(name), to=sql.SQL(target), back=sql.SQL(current))
                )
                lossless = cur.fetchone() is None
                if lossless:
                    cur.execute(
                        sql.SQL("ALTER TABLE {t} ALTER COLUMN {c} TYPE {to} USING {c}::{to}").format(
                            t=final_ident, c=sql.Identifier(name), to=sql.SQL(target)
                        )
                    )
            except _NOT_CONVERTIBLE:
                lossless = False
            except (errors.FeatureNotSupported, errors.UndefinedObject) as exc:
                # Something else of the table's stands in the way (an index the new type has no
                # ordering for). Renaming the column would leave it on the old values.
                cur.execute("ROLLBACK TO SAVEPOINT dr_convert")
                raise PipelineConfigError(
                    f"Incompatible type change for {schema}.{table}.{name}: {current} -> {target}, "
                    f"and the database refused to change the column: {exc.diag.message_primary}. "
                    f"Change what depends on the column, then run the pipeline again."
                ) from None
            if lossless:
                cur.execute("RELEASE SAVEPOINT dr_convert")
                return {"column": name, "change": SchemaChangeKind.CONVERTED.value, "from": current, "to": target}
            cur.execute("ROLLBACK TO SAVEPOINT dr_convert")

        kept = _kept_name(name, taken)
        cur.execute(
            sql.SQL("ALTER TABLE {} RENAME COLUMN {} TO {}").format(
                final_ident, sql.Identifier(name), sql.Identifier(kept)
            )
        )
        cur.execute(
            sql.SQL("COMMENT ON COLUMN {}.{} IS {}").format(
                final_ident,
                sql.Identifier(kept),
                sql.Literal(kept_mark(name, current, target)),
            )
        )
        cur.execute(
            sql.SQL("ALTER TABLE {} ADD COLUMN {} {}").format(final_ident, sql.Identifier(name), sql.SQL(target))
        )
        cur.execute(
            sql.SQL("COMMENT ON COLUMN {}.{} IS {}").format(
                final_ident,
                sql.Identifier(name),
                sql.Literal(REFILLING_MARK),
            )
        )
        return {
            "column": name,
            "change": SchemaChangeKind.KEPT_AS.value,
            "from": current,
            "to": target,
            "kept_as": kept,
        }

    def _refuse_dependent(self, cur, schema: str, table: str, name: str, current: str, target: str) -> None:
        dependent = self._dependent(cur, schema, table, name)
        if dependent:
            # Postgres refuses to retype a column a view, a generated column, a trigger or a
            # policy reads, and a rename would leave it reading the old values for good.
            kind, what = dependent
            raise PipelineConfigError(
                f"Incompatible type change for {schema}.{table}.{name}: {current} -> {target}, "
                + (
                    "and a view uses the column. Drop or change the view, then run the pipeline again."
                    if kind == "pg_rewrite"
                    else f"and {what} uses the column. Drop or change it, then run the pipeline again."
                )
            )

    def _dependent(self, cur, schema: str, table: str, column: str) -> tuple[str, str] | None:
        # Something that reads the column and would follow a rename of it: a view's rule,
        # another column generated from it, a trigger or a row-security policy. The catalog
        # they are in, and the database's own words for the first one found.
        cur.execute(
            "SELECT d.classid::regclass::text, pg_describe_object(d.classid, d.objid, d.objsubid) "
            "FROM pg_depend d JOIN pg_attribute a "
            "ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid "
            "WHERE d.classid IN ('pg_rewrite'::regclass, 'pg_attrdef'::regclass, "
            "'pg_trigger'::regclass, 'pg_policy'::regclass) AND d.deptype = 'n' "
            "AND d.refobjid = to_regclass(format('%%I.%%I', %s::text, %s::text)) "
            "AND a.attname = %s ORDER BY d.classid = 'pg_rewrite'::regclass DESC LIMIT 1",
            (schema, table, column),
        )
        return cur.fetchone()

    def _marks(self, cur, schema: str, table: str) -> dict[str, str]:
        cur.execute(
            "SELECT a.attname, col_description(a.attrelid, a.attnum) FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass(format('%%I.%%I', %s::text, %s::text)) "
            "AND a.attnum > 0 AND NOT a.attisdropped",
            (schema, table),
        )
        return {name: comment for name, comment in cur.fetchall() if comment}

    def _clear_refill_marks(self, cur, final_ident, columns) -> None:
        for column in columns:
            cur.execute(sql.SQL("COMMENT ON COLUMN {}.{} IS NULL").format(final_ident, sql.Identifier(column)))

    def _free_index_name(self, cur, schema: str, table: str, name: str) -> None:
        # No index on the current key exists here, so one already under this name is Ferryman's
        # from an earlier key: drop it, or the CREATE fails on every retry (and it would keep
        # enforcing the old key's uniqueness). Anything else holding the name is not ours.
        cur.execute(
            "SELECT c.relkind, i.indrelid = to_regclass(format('%%I.%%I', %s::text, %s::text)) "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "LEFT JOIN pg_index i ON i.indexrelid = c.oid "
            "WHERE n.nspname = %s AND c.relname = %s",
            (schema, table, schema, name),
        )
        row = cur.fetchone()
        if row is None:
            return
        relkind, on_this_table = row
        if relkind == "i" and on_this_table:
            cur.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(schema, name)))
            return
        raise PipelineConfigError(
            f"{schema}.{name} already exists and is not an index on {schema}.{table}; "
            f"Ferryman needs that name for the unique index on the primary key"
        )

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        records = iter(records)
        first = next(records, None)
        if first is None:
            return
        records = itertools.chain([first], records)
        with self._conn.cursor() as cur:
            kinds = self._column_kinds(cur, self._schema, staging_table)
            data_cols = [c for c in kinds if not c.startswith("_dr_")]
            all_cols = data_cols + list(_STAGING_META) + ["_dr_operation", "_dr_absent"]

            def _lines():
                for r in records:
                    fields = [_copy_field(r.data.get(c), kinds[c]) for c in data_cols]
                    fields.append(_copy_field(r.extracted_at, "scalar"))
                    op = r.operation.value if r.operation is not None else None
                    fields.append(_copy_field(op, "scalar"))
                    absent = [c for c in data_cols if c not in r.data]
                    fields.append(_copy_field(absent or None, "array"))
                    yield "\t".join(fields) + "\n"

            copy_sql = sql.SQL("COPY {} ({}) FROM STDIN").format(
                self._staging_ident(staging_table),
                sql.SQL(", ").join(sql.Identifier(c) for c in all_cols),
            )
            refusal = None
            try:
                cur.copy_expert(copy_sql.as_string(cur), _CopyLineReader(_lines()))
            except psycopg2.errors.DataError as exc:
                refusal = exc
            if refusal is not None:
                raise self._refused(refusal, staging_table, all_cols)
        self._conn.commit()

    def _refused_by(self, exc: psycopg2.Error, stream: str) -> str:
        # The constraint or the column the error names, only when the table has one of that name:
        # a trigger can put a row's value in either field (RAISE ... USING CONSTRAINT).
        kept = "a constraint, a trigger or a column's type"
        constraint, column = exc.diag.constraint_name, exc.diag.column_name
        if self._conn.closed or not (constraint or column):
            return kept
        try:
            self._conn.rollback()
            with self._conn.cursor() as cur:
                cur.execute("SELECT to_regclass(format('%%I.%%I', %s::text, %s::text))::oid", self._locate(stream))
                table = cur.fetchone()[0]
                cur.execute(
                    "SELECT EXISTS (SELECT FROM pg_constraint WHERE conrelid = %(t)s AND conname = %(constraint)s) "
                    "OR EXISTS (SELECT FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE i.indrelid = %(t)s AND c.relname = %(constraint)s), "
                    "EXISTS (SELECT FROM pg_attribute WHERE attrelid = %(t)s AND attname = %(column)s AND attnum > 0)",
                    {"t": table, "constraint": constraint, "column": column},
                )
                has_constraint, has_column = cur.fetchone()
        except psycopg2.Error:
            return kept
        if has_constraint:
            return f"constraint {constraint}"
        return f"column {column}" if has_column else kept

    def _refused(self, exc, staging_table: str, columns: list[str]) -> PipelineConfigError:
        # Postgres names the value in the message and in its CONTEXT ("invalid input syntax
        # for type integer: ..."), which would become the run's error and its alert: named
        # by column, never by value, as the other destinations do (#434).
        # Called past the handler that caught it, as _without_row_values' lookup is.
        self._conn.rollback()
        column = _copy_failed_column(exc, staging_table, columns)
        return PipelineConfigError(
            f"A value of column {column} doesn't fit the destination column's type, "
            f"{self._column_type(staging_table, column)}."
            if column
            else "A value doesn't fit its destination column's type; its value isn't shown."
        )

    reads_text = frozenset({"postgres", "sqlserver", "mysql"})

    def holds_as_text(self, source_type: str) -> bool:
        return _ddl_type(source_type) == "text"

    def reads_column(self, source_type: str, text: str) -> bool:
        # Only a type the column is declared as: the server then reads either path's text into
        # the one value. Anything held as text (an enum, a domain, name[]) stays a record's.
        return _ddl_type(source_type) == source_type

    def write_batch(self, staging_table: str, batch: Batch) -> None:
        # A batch of a PostgreSQL server's own text, which this one reads back as the values that
        # server held, or of a SQL Server's or a MySQL server's, made into text this one reads as
        # a record's value (_as_a_record_lands): written as CSV by Arrow, every value quoted, so that an empty
        # value is never taken for a NULL, which is the one field left bare.
        import pyarrow as pa
        import pyarrow.csv as pcsv

        if not batch.count:
            return
        columns = list(batch.rows.column_names)
        rows = batch.rows
        if batch.text != "postgres":
            rows = _as_a_record_lands(rows, self._staging_types(staging_table), batch.text)
        stamped = rows.append_column(
            _STAGING_META[0], pa.array([batch.extracted_at.isoformat()] * batch.count, pa.string())
        )
        all_cols = columns + list(_STAGING_META)
        written = io.BytesIO()
        pcsv.write_csv(stamped, written, pcsv.WriteOptions(include_header=False, quoting_style="all_valid"))
        written.seek(0)
        with self._conn.cursor() as cur:
            copy_sql = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv)").format(
                self._staging_ident(staging_table),
                sql.SQL(", ").join(sql.Identifier(c) for c in all_cols),
            )
            refusal = None
            try:
                cur.copy_expert(copy_sql.as_string(cur), written)
            except psycopg2.errors.DataError as exc:
                refusal = exc
            if refusal is not None:
                raise self._refused(refusal, staging_table, all_cols)
        self._conn.commit()

    def _staging_types(self, table: str) -> dict[str, str]:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT a.attname, format_type(a.atttypid, NULL) FROM pg_attribute a "
                "WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped",
                (self._staging_ident(table).as_string(cur),),
            )
            types = dict(cur.fetchall())
        self._conn.rollback()
        return types

    def _column_type(self, table: str, column: str) -> str:
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
                "WHERE a.attrelid = %s::regclass AND a.attname = %s",
                (self._staging_ident(table).as_string(cur), column),
            )
            row = cur.fetchone()
        self._conn.rollback()
        return row[0] if row else "unknown"

    def _column_kinds(self, cur, schema: str, table: str) -> dict[str, str]:
        cur.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            (schema, table),
        )
        kinds = {}
        for name, data_type in cur.fetchall():
            if data_type == "ARRAY":
                kinds[name] = "array"
            elif data_type in ("json", "jsonb"):
                kinds[name] = "json"
            else:
                kinds[name] = "scalar"
        return kinds

    def _data_columns(self, cur, schema: str, table: str) -> list[str]:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            (schema, table),
        )
        return [name for (name,) in cur.fetchall() if not name.startswith("_dr_")]

    def _pk_match(self, pk_cols, left, right):
        # "<left>.c = <right>.c AND ..." for the pk columns
        return sql.SQL(" AND ").join(
            sql.SQL("{l}.{c} = {r}.{c}").format(l=left, r=right, c=sql.Identifier(c)) for c in pk_cols
        )

    def _unchanged(self, cur, final_schema, final_table, final_ident, pk, values, live=False):
        # "A row of this key is already in the final table with these values": such a staged
        # row is left out of the upsert, so a row read again unchanged is not rewritten and its
        # _extracted_at stays (when the row last changed). `values` maps each data column to
        # the expression staged for it. Each is compared as the final column's own type, as the
        # insert would store it, and as it is stored, never as its = decides:
        # - a type with no default btree ordering (json, xml, the geometric types, whose =
        #   compares areas, arrays and enums through their polymorphic classes) by its text,
        #   which two different stored values never share;
        # - text of any kind by its text under "C": a column's own collation can be one that
        #   calls 'a' and 'A' equal;
        # - an interval by its text: '1 month' = '30 days'.
        # A numeric stays compared by value (1.0 is 1.00).
        # `live`: a row marked deleted counts as changed, since the upsert brings it back.
        cur.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), t.typcollation <> 0, "
            "t.typname <> 'interval' AND EXISTS ("
            "SELECT 1 FROM pg_opclass oc JOIN pg_am am ON am.oid = oc.opcmethod "
            "WHERE oc.opcintype = a.atttypid AND oc.opcdefault AND am.amname = 'btree') "
            "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_type t ON t.oid = a.atttypid "
            "WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped",
            (final_schema, final_table),
        )
        types = {name: (declared, collated, ordered) for name, declared, collated, ordered in cur.fetchall()}
        same = [
            sql.SQL("u.{c} = ({v})::{t}").format(
                c=sql.Identifier(c),
                v=values[c],
                t=sql.SQL(types[c][0]),
            )
            for c in pk
        ]
        for c, value in values.items():
            if c in pk:
                continue
            declared, collated, ordered = types[c]
            staged = sql.SQL("({})::{}").format(value, sql.SQL(declared))
            if collated:
                form = 'u.{c}::text COLLATE "C" IS NOT DISTINCT FROM ({v})::text COLLATE "C"'
            elif ordered:
                form = "u.{c} IS NOT DISTINCT FROM {v}"
            else:
                form = "u.{c}::text IS NOT DISTINCT FROM ({v})::text"
            same.append(sql.SQL(form).format(c=sql.Identifier(c), v=staged))
        if live:
            same.append(sql.SQL("u.{} IS NULL").format(sql.Identifier(_CURATED_DELETED)))
        return sql.SQL("EXISTS (SELECT 1 FROM {final} u WHERE {same})").format(
            final=final_ident,
            same=sql.SQL(" AND ").join(same),
        )

    def _lineage(self, extracted_at):
        # The lineage columns this pipeline writes (#451), each with what an insert gives it and
        # whether an update rewrites it: `_run_id` wherever `_extracted_at` is written, the run
        # that wrote the values; `_first_seen_at` once, on insert, never again (an update, a refill,
        # a soft-delete mark or a row brought back keeps it). `extracted_at`: the read's time, as
        # the statement names it.
        out = []
        if RUN_ID in self.curated_columns:
            out.append((RUN_ID, sql.SQL("{}::uuid").format(sql.Literal(self.run_id)), True))
        if FIRST_SEEN_AT in self.curated_columns:
            out.append((FIRST_SEEN_AT, extracted_at, False))
        return out

    def _latest_per_key(self, staging_ident, select_sql, key_cols, where_sql=None):
        # One row per PK, most-recent-by-_dr_seq wins — dedups in-batch duplicate keys.
        keys = sql.SQL(", ").join(sql.Identifier(c) for c in key_cols)
        return sql.SQL(
            "SELECT DISTINCT ON ({keys}) {select} FROM {staging} {where} ORDER BY {keys}, _dr_seq DESC"
        ).format(keys=keys, select=select_sql, staging=staging_ident, where=where_sql or sql.SQL(""))

    @_without_row_values
    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
        refill: list[str] | None = None,
    ) -> WriteResult:
        final_schema, final_table = self._locate(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        staging_ident = self._staging_ident(staging_table)
        pk = primary_key_columns

        with self._conn.cursor() as cur:
            data_cols = self._data_columns(cur, self._schema, staging_table)
            col_list = sql.SQL(", ").join(sql.Identifier(c) for c in data_cols)
            self._refuse_null_keys(cur, final_schema, final_table, staging_ident, pk)

            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(staging_ident))
            staged = cur.fetchone()[0]

            # These modes would remove every row on an empty snapshot: refused first.
            if staged == 0 and removes_rows(write_mode, delete_strategy):
                self._refuse_an_empty_snapshot(
                    cur,
                    final_ident,
                    f"{final_schema}.{final_table}",
                    soft=marks_rows(write_mode, delete_strategy),
                )

            deleted = 0
            if write_mode == WriteMode.REPLACE:
                deleted = self._truncate_counted(cur, final_ident)

            ts_col = sql.Identifier(_CURATED_TS)
            lineage = self._lineage(sql.SQL("_dr_extracted_at"))
            insert_cols = sql.SQL(", ").join([col_list, ts_col, *(sql.Identifier(name) for name, _, _ in lineage)])
            select_inner = sql.SQL(", ").join(
                [
                    col_list,
                    sql.SQL("_dr_extracted_at AS {}").format(ts_col),
                    *(sql.SQL("{} AS {}").format(value, sql.Identifier(name)) for name, value, _ in lineage),
                ]
            )

            conflict = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
            update_cols = [c for c in data_cols if c not in pk]
            changed = sql.SQL("")
            if write_mode == WriteMode.MERGE:
                # A staged row the table already holds unchanged is never written; one that
                # differs is rewritten whole, and takes this read's _extracted_at.
                changed = sql.SQL("WHERE NOT ") + self._unchanged(
                    cur,
                    final_schema,
                    final_table,
                    final_ident,
                    pk,
                    {c: sql.SQL("s.{}").format(sql.Identifier(c)) for c in data_cols},
                    live=delete_strategy == DeleteStrategy.SOFT_DELETE,
                )
                set_parts = [sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c)) for c in update_cols]
                set_parts.append(sql.SQL("{0} = EXCLUDED.{0}").format(ts_col))
                set_parts += [
                    sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(name))
                    for name, _, rewritten in lineage
                    if rewritten
                ]
                if delete_strategy == DeleteStrategy.SOFT_DELETE:
                    # A key present in this snapshot is live again. Gated on the strategy so
                    # an IGNORE pipeline never clears markers a previous config set.
                    set_parts.append(sql.SQL("{} = NULL").format(sql.Identifier(_CURATED_DELETED)))
                action = sql.SQL("DO UPDATE SET {}").format(sql.SQL(", ").join(set_parts))
            else:
                # APPEND / REPLACE dedup on the PK so a reprocessed event or a reset
                # watermark never produces a duplicate row; the first write's
                # _extracted_at is kept.
                action = sql.SQL("DO NOTHING")
            latest = self._latest_per_key(staging_ident, select_inner, pk)
            upsert = sql.SQL(
                "INSERT INTO {final} ({cols}) OVERRIDING SYSTEM VALUE "
                "SELECT {cols} FROM ({latest}) s {changed} ON CONFLICT ({conflict}) {action}"
            ).format(
                final=final_ident,
                cols=insert_cols,
                latest=latest,
                changed=changed,
                conflict=conflict,
                action=action,
            )
            upsert = self._counting(cur, upsert, final_ident, pk)
            if self._takes_a_plain_insert(cur, final_schema, final_table):
                inserted, updated = self._insert_into_empty(
                    cur,
                    sql.SQL(
                        "INSERT INTO {final} ({cols}) OVERRIDING SYSTEM VALUE SELECT {cols} FROM ({latest}) s"
                    ).format(final=final_ident, cols=insert_cols, latest=latest),
                    upsert,
                )
            else:
                inserted, updated = self._upsert_counted(cur, upsert)
            if refill:
                # The upsert leaves an existing row alone under APPEND and REPLACE's DO NOTHING;
                # a rebuilt column is filled in those rows too, and only where it is NULL.
                updated += self._refill(cur, final_ident, staging_ident, col_list, pk, refill, data_cols)

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                deleted += self._delete_absent_from_staging(cur, final_ident, staging_ident, pk)
            elif delete_strategy == DeleteStrategy.SOFT_DELETE:
                deleted += self._mark_absent_from_staging(cur, final_ident, staging_ident, pk)

        self._conn.commit()
        return merged(staged, inserted, updated, deleted)

    @_without_row_values
    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
        full_snapshot: bool = False,
        refill: list[str] | None = None,
    ) -> WriteResult:
        final_schema, final_table = self._locate(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        staging_ident = self._staging_ident(staging_table)
        pk = primary_key_columns
        soft = delete_strategy == DeleteStrategy.SOFT_DELETE
        deleted_col = sql.Identifier(_CURATED_DELETED)

        with self._conn.cursor() as cur:
            data_cols = self._data_columns(cur, self._schema, staging_table)
            col_list = sql.SQL(", ").join(sql.Identifier(c) for c in data_cols)
            self._refuse_null_keys(cur, final_schema, final_table, staging_ident, pk)
            if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A change read's snapshot that found no rows would remove (or mark) every row: the
                # guard merge_to_final has. Deletes and truncates are changes, not snapshot rows.
                cur.execute(
                    sql.SQL(
                        "SELECT count(*) FROM {} WHERE _dr_operation IS NULL "
                        "OR _dr_operation NOT IN ('DELETE', 'TRUNCATE')"
                    ).format(staging_ident)
                )
                if cur.fetchone()[0] == 0:
                    self._refuse_an_empty_snapshot(cur, final_ident, f"{final_schema}.{final_table}", soft=soft)

            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(staging_ident))
            staged = cur.fetchone()[0]
            # The rows a delete event removed or marked, of `deleted`.
            removed = 0
            ts_col = sql.Identifier(_CURATED_TS)
            lineage = self._lineage(sql.SQL("l.{}").format(ts_col))
            insert_cols = sql.SQL(", ").join([col_list, ts_col, *(sql.Identifier(name) for name, _, _ in lineage)])
            deleted = 0
            conditions = [sql.SQL("_dr_operation IS DISTINCT FROM 'TRUNCATE'")]
            truncated_at = None
            if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A source TRUNCATE empties the table at that point in the stream: clear the
                # final table and apply only what came after the last one (SOFT_DELETE marks
                # instead, below). (IGNORE never propagates deletes, so it skips TRUNCATE like
                # any DELETE.)
                cur.execute(
                    sql.SQL("SELECT max(_dr_seq) FROM {} WHERE _dr_operation = 'TRUNCATE'").format(staging_ident)
                )
                truncated_at = cur.fetchone()[0]
                if truncated_at is not None:
                    if not soft:
                        deleted += self._truncate_counted(cur, final_ident)
                    conditions.append(sql.SQL("_dr_seq > {}").format(sql.Literal(truncated_at)))
            else:
                conditions.append(sql.SQL("_dr_operation IS DISTINCT FROM 'DELETE'"))
            collapse_filter = sql.SQL("WHERE ") + sql.SQL(" AND ").join(conditions)
            latest = self._latest_per_key(
                staging_ident,
                sql.SQL("{cols}, _dr_extracted_at AS {ts}, _dr_operation").format(cols=col_list, ts=ts_col),
                pk,
                collapse_filter,
            )

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                cur.execute(
                    sql.SQL(
                        "DELETE FROM {final} f WHERE EXISTS "
                        "(SELECT 1 FROM ({latest}) l WHERE l._dr_operation = 'DELETE' AND {match})"
                    ).format(
                        final=final_ident,
                        latest=latest,
                        match=self._pk_match(pk, sql.SQL("f"), sql.SQL("l")),
                    )
                )
                deleted += cur.rowcount
                removed = cur.rowcount
            elif soft:
                # A key's last change a DELETE marks its row; a key the table doesn't have is
                # left alone (a row of only its key would break the columns kept NOT NULL).
                cur.execute(
                    sql.SQL(
                        "UPDATE {final} f SET {col} = now() WHERE f.{col} IS NULL AND EXISTS "
                        "(SELECT 1 FROM ({latest}) l WHERE l._dr_operation = 'DELETE' AND {match})"
                    ).format(
                        final=final_ident,
                        col=deleted_col,
                        latest=latest,
                        match=self._pk_match(pk, sql.SQL("f"), sql.SQL("l")),
                    )
                )
                deleted += cur.rowcount
                removed = cur.rowcount

            update_cols = [c for c in data_cols if c not in pk]
            conflict = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
            set_parts = [sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c)) for c in update_cols]
            set_parts.append(sql.SQL("{0} = EXCLUDED.{0}").format(ts_col))
            set_parts += [
                sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(name))
                for name, _, rewritten in lineage
                if rewritten
            ]
            if soft:
                # A key inserted or updated after its delete is live again.
                set_parts.append(sql.SQL("{} = NULL").format(deleted_col))
            conflict_action = sql.SQL("DO UPDATE SET {}").format(sql.SQL(", ").join(set_parts))

            # A column some event omitted takes the newest value any event in the batch sent
            # for that key, else the final table's current value. Collapsing to the latest row
            # alone would write NULL (or lose an earlier in-batch change) for it.
            omitted = self._omitted_columns(cur, staging_ident, update_cols)
            keys = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
            latest_parts, values = [], []
            for i, c in enumerate(data_cols):
                col = sql.Identifier(c)
                if c not in omitted:
                    latest_parts.append(col)
                    values.append(sql.SQL("l.{}").format(col))
                    continue
                sent = sql.SQL("NOT ({} = ANY(coalesce(_dr_absent, '{{}}'::text[])))").format(sql.Literal(c))
                flag = sql.Identifier(f"_dr_sent_{i}")
                latest_parts.append(
                    sql.SQL(
                        "first_value({col}) OVER (PARTITION BY {keys} ORDER BY {sent} DESC, _dr_seq DESC) "
                        "AS {col}, bool_or({sent}) OVER (PARTITION BY {keys}) AS {flag}"
                    ).format(col=col, keys=keys, sent=sent, flag=flag)
                )
                values.append(sql.SQL("CASE WHEN l.{flag} THEN l.{col} ELSE f.{col} END").format(flag=flag, col=col))
            latest_values = self._latest_per_key(
                staging_ident,
                sql.SQL("{}, _dr_extracted_at AS {}, _dr_operation").format(sql.SQL(", ").join(latest_parts), ts_col),
                pk,
                collapse_filter,
            )
            join_final = (
                sql.SQL("LEFT JOIN {final} f ON {match}").format(
                    final=final_ident, match=self._pk_match(pk, sql.SQL("f"), sql.SQL("l"))
                )
                if omitted
                else sql.SQL("")
            )
            # A change that leaves the row as the table has it (a replayed batch, an update to a
            # column not copied) writes nothing.
            rows = sql.SQL(
                "INSERT INTO {final} ({cols}) OVERRIDING SYSTEM VALUE "
                "SELECT {values}, l.{ts}{lineage} FROM ({latest}) l {join} "
                "WHERE l._dr_operation IS DISTINCT FROM 'DELETE' AND NOT {unchanged}"
            ).format(
                final=final_ident,
                cols=insert_cols,
                values=sql.SQL(", ").join(values),
                ts=ts_col,
                lineage=sql.SQL("").join(sql.SQL(", {}").format(value) for _, value, _ in lineage),
                latest=latest_values,
                join=join_final,
                unchanged=self._unchanged(
                    cur,
                    final_schema,
                    final_table,
                    final_ident,
                    pk,
                    dict(zip(data_cols, values)),
                    live=soft,
                ),
            )
            upsert = self._counting(
                cur, sql.SQL("{} ON CONFLICT ({}) {}").format(rows, conflict, conflict_action), final_ident, pk
            )
            # A first snapshot, or one after a truncate, lands in a table with no rows: one row a
            # key, inserted plainly as merge_to_final's first load is.
            if self._takes_a_plain_insert(cur, final_schema, final_table):
                inserted, updated = self._insert_into_empty(cur, rows, upsert)
            else:
                inserted, updated = self._upsert_counted(cur, upsert)

            if soft and truncated_at is not None:
                # SOFT_DELETE's truncate: every live row no change after it touched. Marked after
                # them, so a key they bring back is never counted as deleted.
                cur.execute(
                    sql.SQL(
                        "UPDATE {final} f SET {col} = now() WHERE f.{col} IS NULL AND NOT EXISTS "
                        "(SELECT 1 FROM ({latest}) l WHERE {match})"
                    ).format(
                        final=final_ident,
                        col=deleted_col,
                        latest=latest,
                        match=self._pk_match(pk, sql.SQL("f"), sql.SQL("l")),
                    )
                )
                deleted += cur.rowcount
            # Staging holds the whole table (snapshot) plus every change since, so a key absent
            # from it was deleted before the snapshot — in a gap no DELETE event survives.
            if full_snapshot and delete_strategy == DeleteStrategy.HARD_DELETE:
                deleted += self._delete_absent_from_staging(cur, final_ident, staging_ident, pk)
            elif full_snapshot and soft:
                deleted += self._mark_absent_from_staging(cur, final_ident, staging_ident, pk)
            # A snapshot's upsert rewrites every column of every key it holds, a rebuilt one
            # included; only a snapshot settles what a rebuild owes.
            if full_snapshot and refill:
                updated += self._refill(cur, final_ident, staging_ident, col_list, pk, refill, data_cols)

        self._conn.commit()
        return changes_applied(staged, inserted, updated, removed, deleted)

    def _refill(self, cur, final_ident, staging_ident, col_list, pk, refill, data_cols) -> int:
        # Fills the rebuilt columns where NULL from the newest staged row per key, then clears
        # their markers: in the merge's transaction, so the fill and the cleared marker commit
        # together. Returns the rows it changed.
        fill = [c for c in refill if c in data_cols and c not in pk]
        changed = 0
        if fill:
            cur.execute(
                sql.SQL("UPDATE {final} f SET {sets} FROM ({latest}) s WHERE {match} AND ({gaps})").format(
                    final=final_ident,
                    sets=sql.SQL(", ").join(
                        sql.SQL("{0} = coalesce(f.{0}, s.{0})").format(sql.Identifier(c)) for c in fill
                    ),
                    latest=self._latest_per_key(staging_ident, col_list, pk),
                    match=self._pk_match(pk, sql.SQL("f"), sql.SQL("s")),
                    gaps=sql.SQL(" OR ").join(
                        sql.SQL("(f.{0} IS NULL AND s.{0} IS NOT NULL)").format(sql.Identifier(c)) for c in fill
                    ),
                )
            )
            changed = cur.rowcount
        self._clear_refill_marks(cur, final_ident, refill)
        return changed

    def _omitted_columns(self, cur, staging_ident, candidates: list[str]) -> set[str]:
        # DELETE and TRUNCATE events omit every non-key column by nature; only other events'
        # omissions (unchanged TOAST values) need the per-column treatment.
        cur.execute(
            sql.SQL(
                "SELECT DISTINCT unnest(_dr_absent) FROM {} "
                "WHERE coalesce(_dr_operation, '') NOT IN ('DELETE', 'TRUNCATE')"
            ).format(staging_ident)
        )
        return {c for (c,) in cur.fetchall()} & set(candidates)

    def _delete_absent_from_staging(self, cur, final_ident, staging_ident, pk) -> int:
        cur.execute(
            sql.SQL("DELETE FROM {final} f WHERE NOT EXISTS (SELECT 1 FROM {staging} s WHERE {match})").format(
                final=final_ident,
                staging=staging_ident,
                match=self._pk_match(pk, sql.SQL("f"), sql.SQL("s")),
            )
        )
        return cur.rowcount

    def _refuse_an_empty_snapshot(self, cur, final_ident, place: str, soft: bool) -> None:
        # Only live rows count under SOFT_DELETE. The transaction is rolled back before the refusal.
        live = sql.SQL(" WHERE {} IS NULL").format(sql.Identifier(_CURATED_DELETED)) if soft else sql.SQL("")
        cur.execute(sql.SQL("SELECT count(*) FROM {}{}").format(final_ident, live))
        existing = cur.fetchone()[0]
        if existing:
            self._conn.rollback()
        refuse_empty_snapshot(existing, place)

    def _mark_absent_from_staging(self, cur, final_ident, staging_ident, pk) -> int:
        # SOFT_DELETE's mark on every live key staging doesn't have. The IS NULL guard keeps it
        # idempotent: without it every run would bump every already-marked row, so the column
        # would report the last run rather than the deletion.
        cur.execute(
            sql.SQL(
                "UPDATE {final} f SET {col} = now() "
                "WHERE f.{col} IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM {staging} s WHERE {match})"
            ).format(
                final=final_ident,
                col=sql.Identifier(_CURATED_DELETED),
                staging=staging_ident,
                match=self._pk_match(pk, sql.SQL("f"), sql.SQL("s")),
            )
        )
        return cur.rowcount

    def _counting(self, cur, upsert, final_ident, pk: list[str]) -> sql.Composed:
        # An upsert that answers with how many rows it inserted and how many it updated, counted in
        # the server, so no row comes back here.
        cur.execute(
            sql.SQL("SELECT relkind = 'p' FROM pg_class WHERE oid = {}::regclass").format(
                sql.Literal(final_ident.as_string(cur))
            )
        )
        if cur.fetchone()[0]:
            # A partitioned table returns no system column. The statement's own reads see the
            # table as it was before the upsert, so a returned key it finds there was updated. A
            # key column is never NULL in a row the key matched.
            keys = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
            return sql.SQL(
                "WITH w AS ({} RETURNING {keys}) SELECT count(*) - count(f.{key}), count(f.{key}) FROM w "
                "LEFT JOIN (SELECT {keys} FROM {}) f ON {}"
            ).format(
                upsert,
                final_ident,
                self._pk_match(pk, sql.SQL("f"), sql.SQL("w")),
                keys=keys,
                key=sql.Identifier(pk[0]),
            )
        # A row the upsert inserted has no deleting transaction yet (xmax = 0); one it updated
        # carries this transaction's id.
        return sql.SQL(
            "WITH w AS ({} RETURNING (xmax = 0) AS inserted) "
            "SELECT count(*) FILTER (WHERE inserted), count(*) FILTER (WHERE NOT inserted) "
            "FROM w"
        ).format(upsert)

    def _upsert_counted(self, cur, upsert) -> tuple[int, int]:
        cur.execute(upsert)
        inserted, updated = cur.fetchone()
        return inserted, updated

    def _takes_a_plain_insert(self, cur, schema: str, table: str) -> bool:
        # ON CONFLICT DO UPDATE fires a table's statement-level UPDATE triggers even when it
        # updates no row, and a plain INSERT never does: a table with one keeps the upsert.
        cur.execute(
            sql.SQL(
                "SELECT NOT EXISTS (SELECT 1 FROM {}) AND NOT EXISTS ("
                "SELECT 1 FROM pg_trigger t "
                "WHERE t.tgrelid = to_regclass(format('%I.%I', {}::text, {}::text)) "
                "AND NOT t.tgisinternal AND t.tgenabled <> 'D' "
                "AND t.tgtype & 1 = 0 AND t.tgtype & 16 <> 0)"
            ).format(sql.Identifier(schema, table), sql.Literal(schema), sql.Literal(table))
        )
        return bool(cur.fetchone()[0])

    def _insert_into_empty(self, cur, insert, upsert) -> tuple[int, int]:
        # A table with no rows (a first load, a REPLACE) takes one row per key with a plain
        # INSERT: ON CONFLICT inserts each row speculatively, a third WAL record and a second
        # index visit a row, which was four fifths of a first load's merge. The key's unique
        # index still refuses a second row for a key, so a row another session committed
        # meanwhile sends the write back to the upsert, which decides as it always did.
        cur.execute("SAVEPOINT dr_first_load")
        try:
            cur.execute(insert)
        except psycopg2.errors.UniqueViolation:
            inserted = None
        else:
            inserted = cur.rowcount
        if inserted is None:
            # Past the handler: the refusal names the row's key (_without_row_values).
            cur.execute("ROLLBACK TO SAVEPOINT dr_first_load")
            return self._upsert_counted(cur, upsert)
        cur.execute("RELEASE SAVEPOINT dr_first_load")
        return inserted, 0

    def _truncate_counted(self, cur, final_ident) -> int:
        # TRUNCATE reports no row count; counting first costs one scan of the table.
        cur.execute(sql.SQL("SELECT count(*) FROM {}").format(final_ident))
        removed = cur.fetchone()[0]
        cur.execute(sql.SQL("TRUNCATE {}").format(final_ident))
        return removed

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        active = {pid.replace("-", "") for pid in active_pipeline_ids}
        # The run carries on with this connection when cleanup fails, so never leave it in
        # an aborted transaction.
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                    (self._schema,),
                )
                staging_tables = [name for (name,) in cur.fetchall() if name.startswith(STAGING_PREFIX)]
                # The active-pipeline list was read before this listing, so a run claimed
                # in between isn't in it. A live run holds its staging table's advisory lock
                # (prepare_staging_table, until close): the precise in-use test. A DROP
                # blocked behind someone else's lock gives up rather than hang this run.
                cur.execute("SET LOCAL lock_timeout = '5s'")
                dropped = 0
                for name in staging_tables:
                    suffix = name[len(STAGING_PREFIX) :]
                    if suffix in active:
                        continue
                    key = _staging_lock_key(self._schema, name)
                    cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
                    if not cur.fetchone()[0]:
                        continue
                    try:
                        cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(self._schema, name)))
                    except Exception:
                        # Session-level locks outlive a rollback; release it before raising.
                        self._conn.rollback()
                        cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
                        raise
                    cur.execute("SELECT pg_advisory_unlock(%s)", (key,))
                    dropped += 1
            self._conn.commit()
            return dropped
        except Exception:
            self._conn.rollback()
            raise

    def drop_final_table(self, stream: str) -> None:
        schema, table = self._locate(stream)
        self._drop(sql.Identifier(schema, table))

    def drop_staging_table(self, staging_table: str) -> None:
        # Bounded like cleanup_stale_staging_tables: a session reading the table (a BI tool
        # in a long transaction) fails the drop instead of hanging the worker behind it.
        try:
            with self._conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '5s'")
                cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(self._staging_ident(staging_table)))
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _drop(self, ident) -> None:
        # Bounded as drop_staging_table is: behind a session with the table open, the drop
        # waited without limit, and every new reader of the table queued behind the drop.
        try:
            with self._conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '5s'")
                cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(ident))
            self._conn.commit()
        except errors.LockNotAvailable:
            self._conn.rollback()
            raise RuntimeError("another session is using the table; try again when it has finished") from None
        except Exception:
            self._conn.rollback()
            raise

    runs_sql = True

    def run_sql(self, sql: str, values: Mapping[str, Value] | None = None) -> int | None:
        # Never on the control plane's own server, whatever schema the connection names: free SQL
        # reaches every schema its login can, Ferryman's users and secrets among them.
        if self._control_plane:
            raise PipelineConfigError(
                "A SQL step can't run on the server that holds Ferryman's own tables. Use a connection to another server."
            )
        # A parameter is a setting of this session, read where the text named it: its value goes
        # to the server as a value of set_config, never into the text.
        text, held = render(sql, values, _read_parameter, _null_parameter)
        try:
            with self._conn.cursor() as cur:
                for number, value in enumerate(held):
                    cur.execute("SELECT set_config(%s, %s, false)", (f"ferryman.p{number}", value))
                # No parameters, so a % in the text is itself, and several statements go as one
                # simple query: one transaction, committed below.
                cur.execute(text)
                rows = cur.rowcount
            self._conn.commit()
        except psycopg2.OperationalError:
            # A dropped connection, a deadlock, a serialization failure, a cancel: not the SQL's fault.
            self._conn.rollback()
            raise
        except psycopg2.Error as exc:
            self._conn.rollback()
            raise PipelineConfigError(_sql_error(exc)) from None
        return rows if rows >= 0 else None

    def cancel(self) -> None:
        # As PostgresSource.cancel. The canceled statement's transaction rolls back, so a
        # merge stopped here leaves the final table as it was.
        conn = self._conn
        if conn is not None:
            conn.cancel()

    def close(self) -> None:
        if self._conn is not None:
            # The staging lock is session-level, and closing the connection releases it only
            # when the server backend exits, which is asynchronous: a run starting right after
            # could still find it held. Released explicitly, best effort (a broken or already
            # closed connection loses its locks with the session anyway).
            try:
                self._conn.rollback()
                with self._conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_unlock_all()")
                self._conn.commit()
            except Exception:
                log.warning("Could not release the advisory locks before closing", exc_info=True)
            finally:
                self._conn.close()
                self._conn = None
