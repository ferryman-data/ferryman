import hashlib
import itertools
import json
import logging
import re
import threading
import uuid
from collections.abc import Iterator
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from ferryman import cloud
from ferryman.connectors.base import (
    ALWAYS_CURATED,
    CURATED,
    FIRST_SEEN_AT,
    RUN_ID,
    AccessCheck,
    BaseDestination,
    CatalogColumn,
    SchemaChanges,
    SourceSchema,
    TableDescription,
    WriteResult,
    data_loss,
    exact_text,
    fraction_digits,
    refuse_lineage_type,
)
from ferryman.connectors.endpoints import check_endpoint
from ferryman.connectors.sqlserver import (
    _ALLOWED_DRIVERS,
    _DEFAULT_DRIVER,
    GuardedCursor,
    _qi,
    open_connection,
    schema_access,
)
from ferryman.enums import DataLossKind, DeleteStrategy, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Record

log = logging.getLogger(__name__)

_STAGING_PREFIX = "_dr_staging_"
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
# A rebuild's markers, kept on the columns as an extended property of this name, as Postgres
# keeps them in column comments: see PostgresDestination._rebuild_column.
# The product's old name: these values are stored on users' tables, so renaming them would hide
# a rebuild in progress.
_MARK = "DataRoute"
_REFILLING = "DataRoute: refilling"
_KEPT = "DataRoute: kept"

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


def _fraction(pg_type: str) -> int:
    # A time or timestamp's fractional seconds: Postgres keeps 6 by default, SQL Server at most 7.
    m = re.search(r"\((\d+)\)", pg_type)
    return min(int(m.group(1)), 7) if m else 6


def _target_type(pg_type: str, key: bool = False) -> str:
    # The SQL Server type a source column (named in canonical Postgres types, SourceSchema) is
    # written as. Anything without an equivalent is text.
    t = pg_type.strip().lower()
    if t.endswith("[]") or t in ("json", "jsonb"):
        out = "nvarchar(max)"
    elif t in ("smallint", "integer", "bigint"):
        out = {"smallint": "smallint", "integer": "int", "bigint": "bigint"}[t]
    elif t.startswith(("numeric", "decimal")):
        p = [int(x) for x in re.findall(r"\d+", t)]
        if not p:
            out = "decimal(38,18)"
        else:
            precision, scale = min(p[0], 38), p[1] if len(p) > 1 else 0
            out = f"decimal({precision},{min(scale, precision)})"
    elif t == "real":
        out = "real"
    elif t == "double precision":
        out = "float"
    elif t == "boolean":
        out = "bit"
    elif t.startswith("character varying"):
        n = _length(t)
        out = f"nvarchar({n})" if n is not None and n <= 4000 else "nvarchar(max)"
    elif t.startswith(("character", "bpchar")):
        n = _length(t) or 1
        out = f"nchar({n})" if n <= 4000 else "nvarchar(max)"
    elif t == "date":
        out = "date"
    elif t.startswith("timestamp"):
        kind = "datetimeoffset" if "with time zone" in t and "without" not in t else "datetime2"
        out = f"{kind}({_fraction(t)})"
    elif t.startswith("time") and "with time zone" not in t.replace("without time zone", ""):
        out = f"time({_fraction(t)})"
    elif t == "uuid":
        out = "uniqueidentifier"
    elif t == "bytea":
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
        return json.dumps(value, default=str)
    return str(value)


def _kept_name(column: str, taken: set[str], day: date | None = None) -> str:
    # "<column>_before_<yyyymmdd>", the column cut to SQL Server's 128 characters, numbered if a
    # rebuild that day already took the name.
    suffix = f"_before_{(day or datetime.now(timezone.utc).date()).strftime('%Y%m%d')}"
    n = 0
    while True:
        n += 1
        tail = suffix if n == 1 else f"{suffix}_{n}"
        name = column[: MAX_NAME_CHARS - len(tail)] + tail
        if name not in taken:
            return name


def _unique_index_name(table: str) -> str:
    return "dr_uk_" + hashlib.sha1(table.encode()).hexdigest()[:16]


class AzureSqlDestination(BaseDestination):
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
    config_schema = {
        "type": "object",
        "properties": {
            "server": {
                "type": "string",
                "title": "Server",
                "examples": ["myserver.database.windows.net"],
                "description": "SQL Server / Azure SQL hostname (e.g. myserver.database.windows.net).",
            },
            "port": {
                "type": "integer",
                "title": "Port",
                "minimum": 1,
                "maximum": 65535,
                "examples": [1433],
                "x-pair": True,
                "description": "Defaults to 1433.",
                "x-width": "short",
            },
            "database": {
                "type": "string",
                "title": "Database",
                "examples": ["warehouse"],
            },
            "schema": {
                "type": "string",
                "title": "Schema",
                "examples": ["dbo"],
                "x-pair": True,
                "description": "Schema to write tables into. Defaults to dbo.",
            },
            "encrypt": {
                "type": "string",
                "title": "Encrypt",
                "enum": ["yes", "no"],
                "default": "yes",
                "description": "Encrypt the connection. Recommended.",
            },
            "trust_server_certificate": {
                "type": "string",
                "title": "Trust server certificate",
                "enum": ["yes", "no"],
                "default": "no",
                "description": "Skip TLS certificate validation. Use 'yes' only for self-signed certs.",
            },
            "odbc_driver": {
                "type": "string",
                "title": "ODBC driver",
                "enum": list(_ALLOWED_DRIVERS),
                "default": _DEFAULT_DRIVER,
            },
            "user": {
                "type": "string",
                "title": "User",
                "x-group": "credentials",
                "description": "SQL login username. Not used with a cloud credential.",
            },
            "password": {
                "type": "string",
                "title": "Password",
                "x-secret": True,
                "description": "Stored encrypted; never returned.",
            },
        },
        # user is required with a password (secrets.check_sign_in): a cloud credential replaces it.
        "required": ["server", "database"],
        "additionalProperties": False,
    }

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        self._last_cursor: GuardedCursor | None = None
        # Held by a cursor's close or cancel and by close(): see GuardedCursor.
        self._cursor_lock = threading.Lock()
        self._schema = "dbo"
        # The staging app locks this session holds, released on close.
        self._locks: set[str] = set()
        # Per staging table, the final table's time columns and the fractional digits each keeps
        # (prepare_staging_table): write_staging cuts a value to them, as CONVERT would round it.
        self._digits: dict[str, dict[str, int]] = {}

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # A numeric whose scale is past the decimal its type maps to (an unbounded one becomes
        # decimal(38,18)) is rounded there; a time keeps up to 7 fractional digits, all SQL
        # Server's own.
        out = []
        for name, src_type in columns.items():
            target = _target_type(src_type, key=name in key)
            if _base(target) == "decimal" and src_type.strip().lower().startswith(("numeric", "decimal")):
                digits = [int(x) for x in re.findall(r"\d+", src_type)]
                if not digits or (len(digits) > 1 and digits[1] > int(_params(target)[1])):
                    out.append(data_loss(name, DataLossKind.NUMERIC_ROUNDED, src_type, target, name in key))
            elif _base(target) in _FRACTIONAL:
                given = fraction_digits(src_type)
                if given is not None and given > int(_params(target)[0]):
                    out.append(data_loss(name, DataLossKind.FRACTION_CUT, src_type, target, name in key))
        return out

    def connect(self, config: dict) -> None:
        # Not pinned to the checked address, as AzureSqlSource: Azure SQL refuses a login made to
        # an IP address.
        check_endpoint(config["server"], config.get("port", 1433), destination=True)
        self._schema = config.get("schema") or "dbo"
        self._named_schema = config.get("schema")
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
        return [
            name
            for (name,) in self._rows(
                "SELECT name FROM sys.schemas "
                "WHERE name NOT IN ('sys', 'INFORMATION_SCHEMA', 'guest') "
                "AND name NOT LIKE 'db[_]%' ORDER BY name"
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

    def _columns(self, schema: str, table: str) -> dict[str, dict]:
        rows = self._rows(
            # The system type, so an alias type compares as what it is made from; the CLR types
            # (geography, geometry, hierarchyid) share one system_type_id that TYPE_NAME can't
            # name, and with a NULL type for one every run failed on it (#258).
            "SELECT c.name, COALESCE(TYPE_NAME(c.system_type_id), TYPE_NAME(c.user_type_id)), "
            "c.max_length, c.precision, c.scale, c.is_nullable, c.collation_name FROM sys.columns c "
            "WHERE c.object_id = OBJECT_ID(?) ORDER BY c.column_id",
            self._ident(schema, table),
        )
        return {
            name: {
                "type": _format_type(type_name, max_length, precision, scale),
                "nullable": bool(nullable),
                "collation": collation,
            }
            for name, type_name, max_length, precision, scale, nullable, collation in rows
        }

    def _marks(self, schema: str, table: str) -> dict[str, str]:
        return {
            name: value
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
            # Every business column is text in staging; the merge converts each to its type.
            staging_defs = [f"{_qi(c)} nvarchar(max) NULL" for c in current_schema.columns] + [
                "_dr_extracted_at nvarchar(40) NULL",
                "_dr_operation nvarchar(10) NULL",
                # The columns an event did not carry, as a JSON array; NULL when it is complete.
                "_dr_absent nvarchar(max) NULL",
                "_dr_seq bigint IDENTITY(1,1) NOT NULL",
            ]
            self._run(f"DROP TABLE IF EXISTS {self._staging(staging_table)}")
            self._run(f"CREATE TABLE {self._staging(staging_table)} ({', '.join(staging_defs)})")

            existing = self._columns(schema, table)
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
                changes = self._reconcile(schema, table, current_schema, existing, pk, type_change)
            self._conn.commit()
            self._digits[staging_table] = {
                name: int(_params(info["type"])[0])
                for name, info in self._columns(schema, table).items()
                if _base(info["type"]) in _FRACTIONAL
            }
            return changes
        except BaseException:
            self._conn.rollback()
            raise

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
            added |= {c["column"] for c in keyed if c["change"] == "added"}
            existing = self._columns(schema, table)

        for name, src_type in source_schema.columns.items():
            target = _target_type(src_type, key=name in pk)
            if name not in existing:
                self._run(f"ALTER TABLE {final} ADD {self._column_def(name, target, True)}")
                changes.append({"column": name, "change": "added", "to": target})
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
                changes.append({"column": name, "change": "widened", "from": current, "to": target})
            elif _is_widening(target, current):
                # The destination column already holds every value of the source's.
                pass
            else:
                changes.append(
                    self._rebuild(schema, table, name, existing, target, pk, type_change, set(source_schema.columns))
                )
                if changes[-1]["change"] == "kept_as":
                    added.add(name)

        # NOT NULL follows the source on columns in both, as on Postgres; ALTER COLUMN restates the
        # type and collation, which it would otherwise reset.
        now = self._columns(schema, table)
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
                changes.append({"column": name, "change": "not_null_set"})
            elif not src_nn and not info["nullable"]:
                self._alter(
                    schema,
                    table,
                    name,
                    self._column_def(name, info["type"], True, info["collation"]),
                    "let it hold NULL, as at the source",
                )
                changes.append({"column": name, "change": "not_null_dropped"})
        # A column the source no longer sends must accept NULL, or every insert fails on it.
        for name, info in now.items():
            # Ferryman's own two keep theirs; a lineage name may be a source column's (review of #453).
            if name in source_schema.columns or name in pk or name in ALWAYS_CURATED or info["nullable"]:
                continue
            self._alter(
                schema,
                table,
                name,
                self._column_def(name, info["type"], True, info["collation"]),
                "let it hold NULL now that the source no longer has it",
            )

        marks = self._marks(schema, table)
        refill = [c for c in source_schema.columns if (marks.get(c) or "").startswith(_REFILLING)]
        columns_now = self._columns(schema, table)
        not_in_source = [
            c
            for c in columns_now
            if c not in source_schema.columns and c not in CURATED and not (marks.get(c) or "").startswith(_KEPT)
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
                changes.append({"column": name, "change": "added", "to": target})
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
            change = "converted"
        else:
            change = "widened"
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
        # unique, or filtered), or making the key's index would fail on its name every run.
        # Index names are per table in SQL Server: one here under this name is Ferryman's. A
        # foreign key on it is checked first, as for the primary key.
        if not pk:
            return
        final = self._ident(schema, table)
        index = _unique_index_name(table)
        rows = self._rows(
            "SELECT i.index_id, c.name, i.is_unique, i.has_filter FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(?) AND i.name = ? AND ic.is_included_column = 0",
            final,
            index,
        )
        cols = [r[1] for r in rows]
        if not rows or (sorted(cols) == sorted(pk) and rows[0][2] and not rows[0][3]):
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
        old_cols = [r[1] for r in rows]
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
        return {"column": ", ".join(pk), "change": "key_replaced", "from": ", ".join(old_cols), "to": ", ".join(pk)}

    def _has_unique_on(self, schema: str, table: str, pk: list[str]) -> bool:
        rows = self._rows(
            "SELECT i.index_id, c.name FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(?) AND i.is_unique = 1 AND ic.is_included_column = 0 "
            "AND i.has_filter = 0",
            self._ident(schema, table),
        )
        by_index: dict = {}
        for index_id, name in rows:
            by_index.setdefault(index_id, set()).add(name)
        return set(pk) in by_index.values()

    def _rebuild(self, schema, table, name, existing, target, pk, type_change, incoming) -> dict:
        current = existing[name]["type"]
        if type_change != TypeChangePolicy.REBUILD:
            raise PipelineConfigError(
                f"Incompatible type change for {schema}.{table}.{name}: {current} -> {target} "
                f"(not a safe widening). Change the destination column yourself, or set the "
                f"pipeline to rebuild the column when its type changes."
            )
        if name in pk:
            raise PipelineConfigError(
                f"Incompatible type change for {schema}.{table}.{name}: {current} -> {target}. "
                f"It is part of the primary key, which a rebuild never changes: change the "
                f"destination column yourself."
            )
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
                    return {"column": name, "change": "converted", "from": current, "to": target}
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
        self._set_mark(
            schema,
            table,
            kept,
            f"{_KEPT}: the values of {name} before its type changed from {current} to {target}.",
            marks,
        )
        self._run(f"ALTER TABLE {final} ADD {self._column_def(name, target, True)}")
        self._set_mark(
            schema,
            table,
            name,
            f"{_REFILLING} from the source after its type changed; cleared by the next run that fills it.",
            marks,
        )
        return {"column": name, "change": "kept_as", "from": current, "to": target, "kept_as": kept}

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        records = iter(records)
        first = next(records, None)
        if first is None:
            return
        pyodbc = self._pyodbc()
        data_cols = [c for c in self._columns(self._schema, staging_table) if not c.startswith("_dr_")]
        all_cols = data_cols + ["_dr_extracted_at", "_dr_operation", "_dr_absent"]
        rows = []
        digits = self._digits.get(staging_table, {})
        for r in itertools.chain([first], records):
            row = [_text(r.data.get(c), digits.get(c, 6)) for c in data_cols]
            row.append(_text(r.extracted_at))
            row.append(r.operation.value if r.operation is not None else None)
            absent = [c for c in data_cols if c not in r.data]
            row.append(json.dumps(absent) if absent else None)
            rows.append(row)
        cur = self._cursor()
        try:
            cur.fast_executemany = True
            # Every parameter is unbounded text: pyodbc would otherwise size each from the first
            # row, and cut or refuse a longer value later.
            cur.setinputsizes([(pyodbc.SQL_WVARCHAR, 0, 0)] * len(all_cols))
            cur.executemany(
                f"INSERT INTO {self._staging(staging_table)} ({', '.join(_qi(c) for c in all_cols)}) "
                f"VALUES ({', '.join('?' * len(all_cols))})",
                rows,
            )
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            cur.close()

    def _convert(self, expr: str, info: dict) -> str:
        # Into a varchar or char, the collation goes on the value before it is converted: the
        # conversion uses its input's code page, so given after, the value went through the
        # database's. A Greek key in a Latin1 database became another letter (N'\u03a9' to
        # 'O'), on another row's key, having passed _check_characters, which reads the
        # column's code page.
        if info["collation"] and _base(info["type"]) in ("varchar", "char"):
            expr = f"{expr} COLLATE {info['collation']}"
        out = f"CONVERT({info['type']}, {expr}{_style(info['type'])})"
        if info["collation"]:
            out += f" COLLATE {info['collation']}"
        return out

    def _latest(
        self, staging_table: str, final_cols: dict, data_cols, pk, where: str = "1 = 1", extra: str = ""
    ) -> None:
        # #dr_latest: one row per key, the newest by staging order, every column converted to the
        # final table's type and collation, so it compares with the final table's directly.
        staging = self._staging(staging_table)
        self._check_lengths(staging, final_cols, data_cols)
        self._check_characters(staging, final_cols, data_cols)
        keys = ", ".join(self._convert(f"{_qi(c)}", final_cols[c]) for c in pk)
        values = ", ".join(f"{self._convert(f's.{_qi(c)}', final_cols[c])} AS {_qi(c)}" for c in data_cols)
        self._run("DROP TABLE IF EXISTS #dr_latest")
        try:
            self._run(
                f"SELECT {values}, CONVERT(datetimeoffset(6), s._dr_extracted_at, 126) AS _dr_ts, "
                f"s._dr_operation{extra} INTO #dr_latest FROM (SELECT *, ROW_NUMBER() OVER "
                f"(PARTITION BY {keys} ORDER BY _dr_seq DESC) AS _dr_rn FROM {staging} WHERE {where}) s "
                f"WHERE s._dr_rn = 1"
            )
        except (self._pyodbc().DataError, self._pyodbc().ProgrammingError):
            self._conn.rollback()
            # Named by column, never by SQL Server's message, which carries the value. A conversion
            # SQL Server can't make is a DataError or, for some types (NaN or an infinity into
            # float, error 8114), a ProgrammingError; anything no column's TRY_CONVERT explains is
            # raised as it came.
            for c in data_cols:
                if self._rows(
                    f"SELECT TOP 1 1 FROM {staging} WHERE {_qi(c)} IS NOT NULL AND "
                    f"TRY_CONVERT({final_cols[c]['type']}, {_qi(c)}{_style(final_cols[c]['type'])}) IS NULL"
                ):
                    raise PipelineConfigError(
                        f"A value of column {c} doesn't fit the destination column's type, {final_cols[c]['type']}."
                    ) from None
            raise

    def _check_lengths(self, staging: str, final_cols: dict, data_cols) -> None:
        # CONVERT cuts text or binary longer than the column without a word: a key over 450
        # characters would become another row's key. Refused instead, naming the column.
        checks = []
        for c in data_cols:
            sqltype = final_cols[c]["type"]
            n = _length(sqltype)
            if n is None:
                continue
            if _base(sqltype) in ("nvarchar", "nchar"):
                checks.append((c, n, f"LEN({_qi(c)} + N'x') - 1 > {n}"))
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
            if _base(sqltype) not in ("varchar", "char"):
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

    def _match(self, pk, left: str = "f", right: str = "l") -> str:
        return " AND ".join(f"{left}.{_qi(c)} = {right}.{_qi(c)}" for c in pk)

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

    def _refill(self, final: str, refill, data_cols, pk) -> int:
        fill = [c for c in refill if c in data_cols and c not in pk]
        if not fill:
            return 0
        sets = ", ".join(f"{_qi(c)} = COALESCE(f.{_qi(c)}, l.{_qi(c)})" for c in fill)
        gaps = " OR ".join(f"(f.{_qi(c)} IS NULL AND l.{_qi(c)} IS NOT NULL)" for c in fill)
        return self._run(f"UPDATE f SET {sets} FROM {final} f JOIN #dr_latest l ON {self._match(pk)} WHERE {gaps}")

    def _lineage(self) -> list[tuple[str, str, bool]]:
        # The lineage columns this pipeline writes (#451), each with what an insert gives it (from
        # #dr_latest's `l`) and whether an update rewrites it: `_run_id` wherever `_extracted_at` is
        # written; `_first_seen_at` once, on insert, never again. The run id is the control plane's
        # uuid, checked as one before it is put in the statement.
        out = []
        if RUN_ID in self.curated_columns:
            run = "NULL" if self.run_id is None else f"CONVERT(uniqueidentifier, '{uuid.UUID(self.run_id)}')"
            out.append((RUN_ID, run, True))
        if FIRST_SEEN_AT in self.curated_columns:
            out.append((FIRST_SEEN_AT, "l._dr_ts", False))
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
        schema, table = self._locate(stream)
        final = self._ident(schema, table)
        staging = self._staging(staging_table)
        pk = primary_key_columns
        try:
            final_cols = self._columns(schema, table)
            data_cols = [c for c in self._columns(self._schema, staging_table) if not c.startswith("_dr_")]
            (staged,) = self._rows(f"SELECT COUNT_BIG(*) FROM {staging}")[0]
            # The empty-snapshot guard, as on Postgres.
            removes_rows = write_mode == WriteMode.REPLACE or delete_strategy in (
                DeleteStrategy.HARD_DELETE,
                DeleteStrategy.SOFT_DELETE,
            )
            if staged == 0 and removes_rows:
                self._refuse_an_empty_snapshot(
                    final,
                    f"{schema}.{table}",
                    soft=write_mode != WriteMode.REPLACE and delete_strategy == DeleteStrategy.SOFT_DELETE,
                )

            self._latest(staging_table, final_cols, data_cols, pk)
            deleted = 0
            if write_mode == WriteMode.REPLACE:
                deleted = self._truncate_counted(final)
            updated = 0
            if write_mode == WriteMode.MERGE:
                sets = [f"{_qi(c)} = l.{_qi(c)}" for c in data_cols if c not in pk]
                sets.append(f"{_qi(_CURATED_TS)} = l._dr_ts")
                sets += [f"{_qi(n)} = {v}" for n, v, rewritten in self._lineage() if rewritten]
                if delete_strategy == DeleteStrategy.SOFT_DELETE:
                    # A key in this snapshot is live again.
                    sets.append(f"{_qi(_CURATED_DELETED)} = NULL")
                differs = self._differs(
                    final_cols,
                    {c: f"l.{_qi(c)}" for c in data_cols if c not in pk},
                    revives=delete_strategy == DeleteStrategy.SOFT_DELETE,
                )
                if differs:
                    updated = self._run(
                        f"UPDATE f SET {', '.join(sets)} FROM {final} f JOIN #dr_latest l ON {self._match(pk)} "
                        f"WHERE {differs}"
                    )
            cols = ", ".join(_qi(c) for c in data_cols)
            # APPEND and REPLACE insert only keys the table lacks; MERGE updated the rest above.
            lineage = self._lineage()
            extra_cols = "".join(f", {_qi(n)}" for n, _, _ in lineage)
            extra_values = "".join(f", {v}" for _, v, _ in lineage)
            inserted = self._run(
                f"INSERT INTO {final} ({cols}, {_qi(_CURATED_TS)}{extra_cols}) "
                f"SELECT {', '.join(f'l.{_qi(c)}' for c in data_cols)}, l._dr_ts{extra_values} FROM #dr_latest l "
                f"WHERE NOT EXISTS (SELECT 1 FROM {final} f WHERE {self._match(pk)})"
            )
            if refill:
                updated += self._refill(final, refill, data_cols, pk)
                self._clear_marks(schema, table, refill)
            written = inserted + updated
            if delete_strategy == DeleteStrategy.HARD_DELETE:
                deleted += self._run(
                    f"DELETE f FROM {final} f WHERE NOT EXISTS (SELECT 1 FROM #dr_latest l WHERE {self._match(pk)})"
                )
            elif delete_strategy == DeleteStrategy.SOFT_DELETE:
                # Guarded on IS NULL, so a row keeps the time it was first seen missing.
                deleted += self._run(
                    f"UPDATE f SET {_qi(_CURATED_DELETED)} = SYSDATETIMEOFFSET() FROM {final} f "
                    f"WHERE f.{_qi(_CURATED_DELETED)} IS NULL "
                    f"AND NOT EXISTS (SELECT 1 FROM #dr_latest l WHERE {self._match(pk)})"
                )
            self._run("DROP TABLE #dr_latest")
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        return WriteResult(
            records_written=written,
            records_skipped=staged - written,
            records_inserted=inserted,
            records_updated=updated,
            records_deleted=deleted,
        )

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
            final_cols = self._columns(schema, table)
            data_cols = [c for c in self._columns(self._schema, staging_table) if not c.startswith("_dr_")]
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
            conditions = ["(_dr_operation IS NULL OR _dr_operation <> 'TRUNCATE')"]
            truncated_at = None
            if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # A source TRUNCATE empties the table at that point in the stream: clear the final
                # table and apply only what came after the last one (SOFT_DELETE marks instead,
                # below).
                (truncated_at,) = self._rows(f"SELECT MAX(_dr_seq) FROM {staging} WHERE _dr_operation = 'TRUNCATE'")[0]
                if truncated_at is not None and not soft:
                    deleted += self._truncate_counted(final)
                if truncated_at is not None:
                    conditions.append(f"_dr_seq > {int(truncated_at)}")
            else:
                conditions.append("(_dr_operation IS NULL OR _dr_operation <> 'DELETE')")
            where = " AND ".join(conditions)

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

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                removed = self._run(
                    f"DELETE f FROM {final} f WHERE EXISTS (SELECT 1 FROM #dr_latest l "
                    f"WHERE l._dr_operation = 'DELETE' AND {self._match(pk)})"
                )
            elif soft:
                # A key the table doesn't have is left alone, as on Postgres.
                removed = self._run(
                    f"UPDATE f SET {deleted_col} = SYSDATETIMEOFFSET() FROM {final} f "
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
            sets = [f"{_qi(c)} = {value(c, f'f.{_qi(c)}')}" for c in update_cols]
            sets.append(f"{_qi(_CURATED_TS)} = l._dr_ts")
            lineage = self._lineage()
            sets += [f"{_qi(n)} = {v}" for n, v, rewritten in lineage if rewritten]
            if soft:
                # A key inserted or updated after its delete is live again.
                sets.append(f"{deleted_col} = NULL")
            # A change that leaves the row as the table has it (a replayed batch, an update to a
            # column not copied) writes nothing.
            differs = self._differs(
                final_cols,
                {c: value(c, f"f.{_qi(c)}") for c in update_cols},
                revives=soft,
            )
            updated = (
                self._run(
                    f"UPDATE f SET {', '.join(sets)} FROM {final} f JOIN #dr_latest l "
                    f"ON {self._match(pk)} WHERE {live} AND ({differs})"
                )
                if differs
                else 0
            )
            cols = ", ".join(_qi(c) for c in data_cols)
            extra_cols = "".join(f", {_qi(n)}" for n, _, _ in lineage)
            extra_values = "".join(f", {v}" for _, v, _ in lineage)
            inserted = self._run(
                f"INSERT INTO {final} ({cols}, {_qi(_CURATED_TS)}{extra_cols}) "
                f"SELECT {', '.join(value(c, 'NULL') for c in data_cols)}, l._dr_ts{extra_values} FROM #dr_latest l "
                f"WHERE {live} AND NOT EXISTS (SELECT 1 FROM {final} f WHERE {self._match(pk)})"
            )
            if soft and truncated_at is not None:
                # SOFT_DELETE's truncate: every live row no change after it touched. Marked after
                # them, so a key they bring back is never counted as deleted.
                deleted += self._run(
                    f"UPDATE f SET {deleted_col} = SYSDATETIMEOFFSET() FROM {final} f "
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
                    f"UPDATE f SET {deleted_col} = SYSDATETIMEOFFSET() FROM {final} f "
                    f"WHERE f.{deleted_col} IS NULL AND {absent}"
                    if soft
                    else f"DELETE f FROM {final} f WHERE {absent}"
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
        # What a change batch skipped: the events it staged that wrote nothing, as merge_to_final
        # counts them (staged - written). An unchanged row, a delete of a row the table doesn't have
        # or under IGNORE, an event a later one for its key replaced, an event before a TRUNCATE,
        # the TRUNCATE itself. Rows a delete event removed are taken off, never the rows a TRUNCATE
        # or a snapshot's absent keys removed: one event removes many of those (#245).
        return WriteResult(
            records_written=inserted + updated,
            records_skipped=max(0, int(staged) - inserted - updated - removed),
            records_inserted=inserted,
            records_updated=updated,
            records_deleted=deleted,
        )

    def _refuse_an_empty_snapshot(self, final: str, place: str, soft: bool) -> None:
        # As on Postgres: only live rows count under SOFT_DELETE. The caller's except rolls back.
        live = f" WHERE {_qi(_CURATED_DELETED)} IS NULL" if soft else ""
        (existing,) = self._rows(f"SELECT COUNT_BIG(*) FROM {final}{live}")[0]
        if existing:
            raise RuntimeError(
                f"The source returned no rows; refusing to remove the {existing} rows "
                f"in {place}. If the source really is empty, clear the destination table yourself."
            )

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
                if name.startswith(_STAGING_PREFIX)
            ]
            # A live run holds its staging table's app lock until close; a DROP behind someone
            # else's lock gives up after 5s rather than hang this run.
            self._run("SET LOCK_TIMEOUT 5000")
            dropped = 0
            try:
                for name in names:
                    if name[len(_STAGING_PREFIX) :] in active:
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

    def run_sql(self, sql: str) -> int | None:
        # One batch, as the driver sends it (`GO` is a client's word, not T-SQL), in the
        # connection's transaction. Every result is read to its end: SQL Server reports an error
        # in a later statement only when its result is reached.
        pyodbc = self._pyodbc()
        cur = self._cursor()
        try:
            cur.execute(sql)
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
        # transaction rolls back, so a merge stopped here leaves the final table as it was.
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
