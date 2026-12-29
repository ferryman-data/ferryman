import logging
import re
import threading
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any

from ferryman import cloud
from ferryman.connectors.base import (
    AccessCheck,
    BaseSource,
    ChangeRead,
    ExactDatetime,
    ExactTime,
    IncrementalRead,
    Read,
    SourceSchema,
)
from ferryman.connectors.endpoints import check_endpoint
from ferryman.connectors.json_values import _kind
from ferryman.connectors.sqlserver import (
    GuardedCursor,
    _qi,
    connection_schema,
    open_connection,
    schema_access,
)
from ferryman.enums import Operation, ReadStrategy
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch, Record

log = logging.getLogger(__name__)

_FETCH_SIZE = 1000
_DEFAULT_PAGE_SIZE = 10_000
_MAX_PAGE_SIZE = 1_000_000
# A read by batches hands over about this much text at a time, in whole pages: a destination
# that copies a batch at a time (SQL Server's) then makes copies of a size worth their sign-in.
_BATCH_BYTES = 8 * 1024 * 1024
# How many rows of a read in one query are fetched at once for a batch.
_BATCH_FETCH_SIZE = 10_000
_FLOAT_PROBE = "SELECT CONVERT(varchar(30), CONVERT(float, 0.1), 3)"
_FLOAT_PROBE_TEXT = "1.0000000000000001e-001"


def _sqlserver_to_pg_type(data_type, char_len, precision, scale, dt_precision=None) -> str:
    # SourceSchema type strings are consumed by the Postgres destination's _ddl_type,
    # which only recognizes Postgres type names (else -> text). So translate SQL Server
    # types to canonical Postgres types (`character varying`, not `varchar`, etc.).
    t = data_type.lower()
    # Seven fractional digits, which only these three types have, are named: a destination that
    # keeps them makes its column so, and one that can't says so (lossy_columns, #264). Six or fewer
    # stay unnamed, as Postgres's default of 6, so no existing destination column changes.
    seven = "(7)" if t in _FRACTIONAL_KEY_TYPES and dt_precision == 7 else ""
    match t:
        case "int":
            return "integer"
        case "bigint" | "smallint":
            return t
        case "tinyint":
            return "smallint"  # SQL Server tinyint is 1-byte unsigned (0-255)
        case "bit":
            return "boolean"
        case "decimal" | "numeric":
            if precision is None:
                return "numeric"
            return f"numeric({precision},{scale or 0})"
        case "money":
            return "numeric(19,4)"
        case "smallmoney":
            return "numeric(10,4)"
        case "float":
            return "double precision"
        case "real":
            return "real"
        case "varchar" | "nvarchar":
            return "text" if char_len in (None, -1) else f"character varying({char_len})"
        case "char" | "nchar":
            return f"character({char_len})" if char_len not in (None, -1) else "character"
        case "text" | "ntext":
            return "text"
        case "date":
            return "date"
        case "datetime" | "datetime2" | "smalldatetime":
            return f"timestamp{seven} without time zone"
        case "datetimeoffset":
            return f"timestamp{seven} with time zone"
        case "time":
            return f"time{seven} without time zone"
        case "uniqueidentifier":
            return "uuid"
        # "timestamp" is SQL Server's old name for rowversion, binary(8), not a date/time.
        case "binary" | "varbinary" | "image" | "timestamp" | "rowversion":
            return "bytea"
        case _:
            return "text"


_NAIVE_DATETIME_TYPES = frozenset({"datetime", "datetime2", "smalldatetime"})
_BINARY_TYPES = frozenset({"binary", "varbinary", "timestamp", "rowversion"})


def _cursor_param(value, sqlserver_type: str | None):
    # The watermark is stored as an isoformat string. Bound back as a string, SQL Server's
    # datetime rejects its six fractional digits, so naive datetime cursors go back to a
    # datetime. Not datetimeoffset: pyodbc drops tzinfo when binding, and SQL Server parses
    # the isoformat string (offset included) correctly; date and time strings parse too.
    if isinstance(value, str) and sqlserver_type in _NAIVE_DATETIME_TYPES:
        return datetime.fromisoformat(value)
    # A binary cursor (rowversion) is stored as \x<hex>; bound as a string, SQL Server
    # refuses the comparison ("Implicit conversion from nvarchar to timestamp").
    if isinstance(value, str) and sqlserver_type in _BINARY_TYPES and value.startswith("\\x"):
        return bytes.fromhex(value[2:])
    return value


# CLR types pyodbc can't read (ODBC type -151); ToString() gives their text form
# (hierarchyid /1/, WKT for the spatial types) and NULL for NULL.
_CLR_TYPES = frozenset({"hierarchyid", "geography", "geometry"})


# A column read whole as text, since pyodbc cuts these types to microseconds: its read type is
# the SQL Server type with its seven digits named (_read_columns), and its text, style 121, becomes
# an ExactDatetime or ExactTime (_exact_value). Six digits or fewer are read as before.
_EXACT_TYPES = frozenset({"datetime2(7)", "time(7)", "datetimeoffset(7)"})
_EXACT_TEXT = re.compile(
    r"(?:(\d{4})-(\d{2})-(\d{2}) )?(\d{2}):(\d{2}):(\d{2})\.(\d{7})(?: ([+-])(\d{2}):(\d{2}))?",
    re.ASCII,
)


def _read_columns(described) -> list[tuple[str, str]]:
    # Each column with the type a read selects it by: its own, or one of _EXACT_TYPES.
    return [
        (row[0], f"{row[1].lower()}(7)" if row[1].lower() in _FRACTIONAL_KEY_TYPES and row[5] == 7 else row[1])
        for row in described
    ]


# SQL Server's errors for a value that doesn't convert that pyodbc raises as a ProgrammingError:
# 8114, converting to a numeric type; 8115, an arithmetic overflow converting one.
_VALUE_ERRORS = frozenset({"8114", "8115"})


def _error_number(exc) -> str | None:
    # SQL Server's error number, from the driver's message: "... (245) (SQLFetch)".
    found = re.search(r"\((\d+)\) \(SQL\w+\)", str(exc.args[-1]) if exc.args else "")
    return found.group(1) if found else None


def _plain(dtype: str | None) -> str | None:
    # A read type as the SQL Server type it names.
    return dtype[: -len("(7)")] if dtype in _EXACT_TYPES else dtype


def _exact_value(text: str | None):
    # Style 121's text of a datetime2(7), datetimeoffset(7) or time(7) as the value it names, all
    # seven digits kept in its `text`.
    if text is None:
        return None
    m = _EXACT_TEXT.fullmatch(text)
    if m is None:
        raise RuntimeError(f"SQL Server gave a time in a form it doesn't use for style 121 ({len(text)} characters)")
    year, month, day, hour, minute, second, fraction, sign, tz_h, tz_m = m.groups()
    clock = f"{hour}:{minute}:{second}.{fraction}"
    value: ExactDatetime | ExactTime
    if year is None:
        value = ExactTime(int(hour), int(minute), int(second), int(fraction[:6]))
        value.text = clock
        return value
    tz = None
    offset = ""
    if sign is not None:
        delta = timedelta(hours=int(tz_h), minutes=int(tz_m))
        tz = timezone(-delta if sign == "-" else delta)
        offset = f"{sign}{tz_h}:{tz_m}"
    value = ExactDatetime(int(year), int(month), int(day), int(hour), int(minute), int(second), int(fraction[:6]), tz)
    value.text = f"{year}-{month}-{day}T{clock}{offset}"
    return value


def _highest(best, values, dtype: str):
    # The highest of a page's cursor values and the highest before it, as the executor keeps it
    # for records: the first of two that compare alike, never a NULL. A datetime2(7) or a
    # time(7) arrives as text of one width, which sorts as its value does: compared cut to the
    # microseconds a record's value compares by, and only the highest is made the value.
    if dtype not in _EXACT_TYPES:
        top = max((v for v in values if v is not None), default=None)
        return top if top is not None and (best is None or top > best) else best
    if dtype == "datetimeoffset(7)":
        top = max((_exact_value(v) for v in values if v is not None), default=None)
        return top if top is not None and (best is None or top > best) else best
    cut = 26 if dtype == "datetime2(7)" else 15
    text = None
    for v in values:
        if v is not None and (text is None or v[:cut] > text[:cut]):
            text = v
    top = _exact_value(text)
    return top if top is not None and (best is None or top > best) else best


def _exact_columns(columns) -> list[str]:
    return [name for name, dtype in columns or () if dtype in _EXACT_TYPES]


def _with_exact(data: dict, exact: list[str]) -> dict:
    for name in exact:
        if name in data:
            data[name] = _exact_value(data[name])
    return data


def _select_expr(name: str, dtype: str, alias: str | None = None) -> str:
    # pyodbc can't read sql_variant either (-150); its widest value fits nvarchar(4000).
    column = f"{alias}.{_qi(name)}" if alias else _qi(name)
    if dtype == "sql_variant":
        return f"CAST({column} AS nvarchar(4000)) AS {_qi(name)}"
    if dtype in _CLR_TYPES:
        return f"{column}.ToString() AS {_qi(name)}"
    if dtype in _EXACT_TYPES:
        return f"CONVERT(nvarchar(40), {column}, 121) AS {_qi(name)}"
    return column


# How a read by batches selects a column, by its SQL Server type: the text the server itself makes
# of the value, in a form that doesn't follow the session's language or date format, so no value
# becomes a Python object to be written out again. A whole number and a decimal as CONVERT writes
# them; money with its four places (style 2); a float with every digit that tells it from the
# next (style 3, 17 for a float and for a real as the double a record carries); a date as ISO 8601
# (style 23) and a time with its type's own digits (style 121); bytes as hex with no 0x (style 2).
_TEXT_FORMS = {
    **dict.fromkeys(("tinyint", "smallint", "int", "bigint"), "CONVERT(varchar(20), {})"),
    "bit": "CONVERT(char(1), {})",
    **dict.fromkeys(("decimal", "numeric"), "CONVERT(varchar(41), {})"),
    **dict.fromkeys(("money", "smallmoney"), "CONVERT(varchar(30), {}, 2)"),
    **dict.fromkeys(("float", "real"), "CONVERT(varchar(30), {}, 3)"),
    "date": "CONVERT(char(10), {}, 23)",
    **dict.fromkeys(
        ("datetime", "smalldatetime", "datetime2", "datetimeoffset", "time"), "CONVERT(varchar(40), {}, 121)"
    ),
    **dict.fromkeys(
        ("binary", "varbinary", "image", "timestamp", "rowversion"),
        "CONVERT(varchar(max), CONVERT(varbinary(max), {}), 2)",
    ),
}
# The types a record carries as a str already, selected for a batch as for a record: text, and
# those _select_expr makes text of.
_STR_TYPES = frozenset(
    {"char", "varchar", "nchar", "nvarchar", "text", "ntext", "xml", "uniqueidentifier", "sql_variant", *_CLR_TYPES}
)


def _as_text(name: str, dtype: str) -> str | None:
    # A column as a read by batches selects it; None for a type with no form here (one SQL
    # Server has gained since), which keeps its table's read on records.
    plain = (_plain(dtype) or "").lower()
    if plain in _STR_TYPES:
        return _select_expr(name, plain)
    form = _TEXT_FORMS.get(plain)
    return None if form is None else f"{form.format(_qi(name))} AS {_qi(name)}"


# Leaves out a graph table's internal columns, which the catalog lists and no statement may name
# (error 13908): the only hidden columns that aren't generated always.
_COLUMN_IS = (
    "ISNULL(COLUMNPROPERTY(OBJECT_ID(QUOTENAME(TABLE_SCHEMA) + '.' + QUOTENAME(TABLE_NAME)), COLUMN_NAME, '{}'), 0)"
)
_SELECTABLE = f"NOT ({_COLUMN_IS.format('IsHidden')} = 1 AND {_COLUMN_IS.format('GeneratedAlwaysType')} = 0)"


def _select_list(columns, alias: str | None = None) -> str:
    return ", ".join(_select_expr(name, dtype, alias) for name, dtype in columns)


def _build_changes_query(schema: str, table: str, key, columns) -> str:
    # The changes past a version (the one parameter), each as its operation, the key change
    # tracking reports, whether the row is still in the table, then the row's current values.
    # A deleted row has only its key: the outer join finds nothing for it. Deletes come first
    # within a version: a pipeline keyed on part of the primary key (a unique id in (id, line)) gets
    # a delete and an insert of one key from one UPDATE, and the last of a key's rows is kept.
    name = f"{_qi(schema)}.{_qi(table)}"
    types = dict(columns)
    on = " AND ".join(f"t.{_qi(k)} = ct.{_qi(k)}" for k in key)
    return (
        f"SELECT ct.SYS_CHANGE_OPERATION, {_select_list([(k, types[k]) for k in key], 'ct')}, "
        f"CASE WHEN t.{_qi(key[0])} IS NULL THEN 0 ELSE 1 END, {_select_list(columns, 't')} "
        f"FROM CHANGETABLE(CHANGES {name}, ?) AS ct LEFT JOIN {name} AS t ON {on} "
        f"ORDER BY ct.SYS_CHANGE_VERSION, CASE WHEN ct.SYS_CHANGE_OPERATION = 'D' THEN 0 ELSE 1 END"
    )


# What a change tracking problem's fix suggests for CHANGE_RETENTION: longer than any pause a
# pipeline is likely to take, since a position older than it costs a full read.
_CHANGE_RETENTION = "7 DAYS"


def _build_extract_query(
    schema: str, table: str, cursor_column, inclusive: bool, columns=None, select: str | None = None, mark: str = "?"
) -> str:
    select = select or (_select_list(columns) if columns else "*")
    query = f"SELECT {select} FROM {_qi(schema)}.{_qi(table)}"
    if cursor_column:
        query += f" WHERE {_cursor_predicate(cursor_column, inclusive, mark)}"
    return query


def _cursor_operator(inclusive: bool) -> str:
    return ">=" if inclusive else ">"


def _cursor_predicate(cursor_column: str, inclusive: bool, mark: str = "?") -> str:
    # NULL never compares past a watermark; re-reading such rows is harmless (writes
    # dedup on the PK) and is the only way they ever get synced.
    name = _qi(cursor_column)
    return f"({name} {_cursor_operator(inclusive)} {mark} OR {name} IS NULL)"


def _mark(dtype: str | None) -> str:
    # A watermark as its cursor compares with it. A datetime keeps thirds of a hundredth of a
    # second and the driver gives them as whole milliseconds: .0066667 arrives as .007, which is
    # past the very row it was read from unless it is a datetime again.
    return "CAST(? AS datetime)" if (dtype or "").lower() == "datetime" else "?"


_PLAIN_KEY_TYPES = frozenset(
    {
        "tinyint",
        "smallint",
        "int",
        "bigint",
        "bit",
        "money",
        "smallmoney",
        "date",
        "datetime",
        "smalldatetime",
        "uniqueidentifier",
    }
)
_SIZED_KEY_TYPES = frozenset({"char", "varchar", "nchar", "nvarchar", "binary", "varbinary"})
_CHAR_KEY_TYPES = frozenset({"char", "varchar", "nchar", "nvarchar"})
_FRACTIONAL_KEY_TYPES = frozenset({"datetime2", "time", "datetimeoffset"})


def _declared_type(dtype, char_len, precision, scale, dt_precision) -> str | None:
    # The column's type as declared, from INFORMATION_SCHEMA's row: decimal(38,2), not decimal,
    # which is decimal(18,0). None: a type that can't be paged on.
    t = dtype.lower()
    if t in _PLAIN_KEY_TYPES:
        return t
    if t in ("decimal", "numeric"):
        return f"{t}({precision},{scale or 0})"
    if t in _SIZED_KEY_TYPES and char_len not in (None, -1):
        return f"{t}({char_len})"
    if t in _FRACTIONAL_KEY_TYPES and dt_precision is not None:
        return f"{t}({dt_precision})"
    if t in ("timestamp", "rowversion"):
        return "binary(8)"
    return None


def _key_cast(dtype, char_len, precision, scale, dt_precision, collation) -> str | None:
    # A key value is compared as the column's own declared type: a parameter compared as
    # some other type (a datetime2 against a datetime column) can sort a row before itself.
    # Character values take the column's collation before the CAST: a CAST alone converts
    # them through the database's code page, and a Greek key in a Latin1 database came back
    # as '???' and compared below every row. None: the column can't be paged on.
    t = dtype.lower()
    target = _declared_type(dtype, char_len, precision, scale, dt_precision)
    if target is None:
        return None
    if t in _CHAR_KEY_TYPES and collation:
        return f"CAST(? COLLATE {collation} AS {target})"
    return f"CAST(? AS {target})"


def _bookmark_expr(name: str, dtype: str) -> str:
    # How a page reports its last key. pyodbc cuts datetime2, time and datetimeoffset to
    # microseconds (and binding drops the offset), so a key like .1234567 came back as
    # .123456 and the next page re-read it; style 121 is the exact value as text.
    if dtype.lower() in _FRACTIONAL_KEY_TYPES:
        return f"CONVERT(nvarchar(40), {_qi(name)}, 121)"
    return _qi(name)


def _build_page_query(
    schema: str, table: str, order, where: str | None, columns=None, select: str | None = None
) -> str:
    # Keyset paging, `order` being (name, dtype, cast) in index order: each page is an index
    # seek past the last row read. Every row ends with the order's bookmark columns.
    # Parameters: the page size, then those of `where`. `select`: the select list itself, for
    # a read that selects its columns some other way (a read by batches).
    select = select or (_select_list(columns) if columns else "*")
    bookmark = ", ".join(_bookmark_expr(name, dtype) for name, dtype, _ in order)
    query = f"SELECT TOP (?) {select}, {bookmark} FROM {_qi(schema)}.{_qi(table)} AS src"
    if where:
        query += f" WHERE {where}"
    # Qualified: the bookmark repeats the order's columns, so a bare name is ambiguous here.
    return query + " ORDER BY " + ", ".join(f"src.{_qi(name)}" for name, _, _ in order)


def _after(order, last: list) -> tuple[str, list]:
    # The rows past `last`, a bookmark, in `order`, and the parameters that predicate takes.
    terms = []
    for i, (name, _, cast) in enumerate(order):
        equal = [f"{_qi(n)} = {c}" for n, _, c in order[:i]]
        terms.append("(" + " AND ".join(equal + [f"{_qi(name)} > {cast}"]) + ")")
    predicate = " OR ".join(terms)
    params = [p for i in range(len(last)) for p in last[: i + 1]]
    if len(order) > 1:
        # The leading bound lets the optimizer seek; the OR alone can turn into a scan.
        predicate = f"{_qi(order[0][0])} >= {order[0][2]} AND ({predicate})"
        params = [last[0], *params]
    return predicate, params


def _key_page_filter(order):
    def page_filter(last):
        return (None, []) if last is None else _after(order, last)

    return page_filter


def _cursor_page_filter(order, inclusive: bool, watermark):
    # `order` is the cursor, then the rest of the primary key. NULL cursors sort first and
    # are always read (see _cursor_predicate); past them the pages run in (cursor, key)
    # order, and every cursor past a bookmark's is past the watermark too.
    name = _qi(order[0][0])
    mark = _mark(order[0][1])

    def page_filter(last):
        if last is None:
            return _cursor_predicate(order[0][0], inclusive, mark), [watermark]
        if last[0] is None:
            after, params = _after(order[1:], last[1:])
            return (
                f"(({name} IS NULL AND {after}) OR {name} {_cursor_operator(inclusive)} {mark})",
                [*params, watermark],
            )
        return _after(order, last)

    return page_filter


def _capped_page_filter(order, inclusive: bool, watermark):
    # A capped read's pages: as _cursor_page_filter, and from the start of the table (NULL
    # cursors first, where SQL Server sorts them) when there is no watermark yet.
    if watermark is not None:
        return _cursor_page_filter(order, inclusive, watermark)
    name = _qi(order[0][0])

    def page_filter(last):
        if last is None:
            return None, []
        if last[0] is None:
            after, params = _after(order[1:], last[1:])
            return f"(({name} IS NULL AND {after}) OR {name} IS NOT NULL)", params
        return _after(order, last)

    return page_filter


class AzureSqlSource(BaseSource):
    name = "azuresql"
    display_name = "SQL Server / Azure SQL"
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CHANGE_TRACKING]
    # For CHANGE_TRACKING, the only change read this source has.
    cdc_prerequisites = [
        "Change tracking on for the database: ALTER DATABASE [database] SET CHANGE_TRACKING = ON "
        f"(CHANGE_RETENTION = {_CHANGE_RETENTION}, AUTO_CLEANUP = ON).",
        "Snapshot isolation allowed on the database: ALTER DATABASE [database] SET ALLOW_SNAPSHOT_ISOLATION ON.",
        "A primary key on the table, and change tracking on for it: ALTER TABLE [schema].[table] "
        "ENABLE CHANGE_TRACKING.",
        "The source user allowed to read its changes: GRANT VIEW CHANGE TRACKING ON [schema].[table] TO [user].",
    ]
    database_settings = {"server": None, "port": 1433, "database": None}
    names_ignore_case = True
    namespace_key = "schema"
    namespace_label = "Schema"
    default_namespace = "dbo"
    # An Entra token names who signs in, so a credential replaces the user as well as the password.
    cloud_database = cloud.AZURE_SQL
    cloud_replaces = ("user", "password")
    cloud_needs = {
        cloud.AZURE: (
            "Encrypt yes, Trust server certificate no, a server ending in .database.windows.net, and "
            "a database user for the app: CREATE USER [app name] FROM EXTERNAL PROVIDER."
        ),
    }
    config_schema = connection_schema(
        database_example="app",
        schema_description="Schema to read tables from. Defaults to dbo.",
        reading={
            "page_size": {
                "type": "integer",
                "title": "Rows per query",
                "minimum": 1,
                "maximum": _MAX_PAGE_SIZE,
                "examples": [_DEFAULT_PAGE_SIZE],
                "description": (
                    "A table with a primary key is read in queries of this many rows, each "
                    "finished before anything is written, so a long read holds no locks while "
                    "Ferryman writes. Larger is fewer queries and more worker memory. "
                    f"Defaults to {_DEFAULT_PAGE_SIZE:,}."
                ),
            },
        },
    )

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        self._last_cursor: GuardedCursor | None = None
        # Held by a cursor's close or cancel and by close(): see GuardedCursor.
        self._cursor_lock = threading.Lock()
        self._schema = "dbo"
        self._page_size = _DEFAULT_PAGE_SIZE
        self._resume: dict | None = None
        self._version: int | None = None
        self._full_snapshot = False
        self._highest: Any = None
        self._canceled = False

    def connect(self, config: dict) -> None:
        # Not pinned to the checked address, unlike Postgres: Azure SQL's gateway routes a login by
        # the server's name and refuses one made to an IP address, so the driver resolves the name
        # again (a known limit; neither the control plane nor the metadata service speaks TDS).
        check_endpoint(config["server"], config.get("port", 1433))
        self._schema = config.get("schema") or "dbo"
        # As the connection names it: none, when it leaves the schema to each pipeline.
        self._named_schema = config.get("schema")
        self._page_size = config.get("page_size", _DEFAULT_PAGE_SIZE)
        self._conn = open_connection(config, self.cloud_token)
        self._canceled = False

    def access_checks(self) -> list[AccessCheck]:
        cur = self._cursor()
        try:
            return schema_access(cur, self._named_schema, create=False)
        finally:
            cur.close()

    def _locate(self, stream: str) -> tuple[str, str]:
        # A stream is a bare table name in the connection's schema; a dot is part of the
        # name. Splitting "schema.table" broke dotted names and sent the destination's
        # writes into the source's schema name instead of its own configured schema.
        return self._schema, stream

    def list_namespaces(self) -> list[str]:
        # 16384 to 16399: the schemas of the fixed database roles (db_owner), told by their ids,
        # since a schema of anyone's own may be named db_ too.
        cur = self._cursor()
        cur.execute(
            "SELECT name FROM sys.schemas "
            "WHERE name NOT IN ('sys', 'INFORMATION_SCHEMA', 'guest') "
            "AND schema_id NOT BETWEEN 16384 AND 16399 ORDER BY name"
        )
        namespaces = [name for (name,) in cur.fetchall()]
        cur.close()
        return namespaces

    def list_streams(self) -> list[str]:
        cur = self._cursor()
        cur.execute(
            "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA = ? AND TABLE_TYPE IN ('BASE TABLE', 'VIEW') "
            "ORDER BY TABLE_NAME",
            self._schema,
        )
        streams = [name for (name,) in cur.fetchall()]
        cur.close()
        return streams

    def discover(self, stream: str) -> SourceSchema:
        schema_name, table = self._locate(stream)
        cur = self._cursor()
        cur.execute(
            "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, "
            "NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE, DATETIME_PRECISION "
            "FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? AND {_SELECTABLE} ORDER BY ORDINAL_POSITION",
            schema_name,
            table,
        )
        rows = cur.fetchall()
        cur.close()
        columns = {
            name: _sqlserver_to_pg_type(dtype, char_len, precision, scale, dt_precision)
            for name, dtype, char_len, precision, scale, _, dt_precision in rows
        }
        not_null = {name for name, _, _, _, _, nullable, _ in rows if nullable == "NO"}
        return SourceSchema(
            stream=stream,
            columns=columns,
            not_null=not_null,
            primary_key=self._primary_key(schema_name, table),
        )

    def _primary_key(self, schema_name: str, table: str) -> list[str]:
        cur = self._cursor()
        cur.execute(
            "SELECT c.name FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(QUOTENAME(?) + '.' + QUOTENAME(?)) "
            "AND i.is_primary_key = 1 AND ic.is_included_column = 0 "
            "ORDER BY ic.key_ordinal",
            schema_name,
            table,
        )
        key = [name for (name,) in cur.fetchall()]
        cur.close()
        return key

    def _describe(self, schema_name: str, table: str) -> list:
        cur = self._cursor()
        cur.execute(
            "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, "
            "NUMERIC_SCALE, DATETIME_PRECISION, COLLATION_NAME "
            "FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? AND {_SELECTABLE} ORDER BY ORDINAL_POSITION",
            schema_name,
            table,
        )
        described = cur.fetchall()
        cur.close()
        return described

    def extract(self, stream: str, state: Read | None) -> Iterator[Record]:
        yield from self._readable(stream, self._extract(stream, state))

    @staticmethod
    def _readable(stream: str, rows: Iterator) -> Iterator:
        import pyodbc

        try:
            yield from rows
        except (pyodbc.DataError, pyodbc.ProgrammingError) as exc:
            # The source's own query failed on a value it holds (a view's CONVERT): SQL Server's
            # message quotes it. Its error number and where, never the value; no retry changes it.
            # A conversion fails as a DataError, or for some types as a ProgrammingError (8114).
            number = _error_number(exc)
            if isinstance(exc, pyodbc.ProgrammingError) and number not in _VALUE_ERRORS:
                raise
            raise PipelineConfigError(
                f"Reading {stream} failed on a value it holds (SQL Server error {number}). Correct the row, or "
                "the view's definition, at the source"
            ) from None

    batch_text = "sqlserver"

    def hands_over(self, stream: str, columns: list[str]) -> bool:
        schema_name, table = self._locate(stream)
        types = dict(_read_columns(self._describe(schema_name, table)))
        if not all(c in types and _as_text(c, types[c]) is not None for c in columns):
            return False
        floats = any((_plain(types[c]) or "").lower() in ("float", "real") for c in columns)
        return not floats or self._writes_a_floats_every_digit()

    def _writes_a_floats_every_digit(self) -> bool:
        # Style 3 is a float's 17 digits only from SQL Server 2016: asked of the server itself,
        # since Azure SQL's version number is an older one. Any other answer keeps records.
        import pyodbc

        cur = self._cursor()
        try:
            cur.execute(_FLOAT_PROBE)
            return cur.fetchone()[0] == _FLOAT_PROBE_TEXT
        except pyodbc.Error:
            return False
        finally:
            cur.close()

    def carried_as_text(self, stream: str, columns: list[str]) -> set[str]:
        schema_name, table = self._locate(stream)
        types = dict(_read_columns(self._describe(schema_name, table)))
        return {c for c in columns if (_plain(types.get(c)) or "").lower() in _STR_TYPES}

    def highest_cursor(self):
        return self._highest

    def extract_batches(self, stream: str, columns: list[str], read: IncrementalRead | None = None) -> Iterator[Batch]:
        yield from self._readable(stream, self._extract_batches(stream, columns, read))

    def _extract_batches(self, stream: str, columns: list[str], read: IncrementalRead | None) -> Iterator[Batch]:
        # The rows _extract gives for this read, by the same pages or the same one query, each
        # column selected as the server's text of it (_as_text) and gathered into string columns
        # as it arrives. An incremental read's cursor is selected once more, as a record carries
        # it, after the columns: the highest of those is the read's (highest_cursor).
        import pyarrow as pa

        schema_name, table = self._locate(stream)
        self._highest = None
        described = self._describe(schema_name, table)
        types = dict(_read_columns(described))
        self._check_watermark(schema_name, table, described, list(types.items()), read)
        select = ", ".join(str(_as_text(c, types[c])) for c in columns)
        cursor_type = ""
        if read is not None:
            cursor_type = types.get(read.cursor_column, "")
            select += f", {_select_expr(read.cursor_column, cursor_type)}"
        width = len(columns)
        kinds = [(c, pa.string()) for c in columns]
        held: list = []
        size = 0

        def gathered(rows: list) -> Iterator[Batch]:
            # A page's rows as string columns at once, so its Python values go, then handed on
            # with the pages before it once they are a batch's size; every page left, at the end.
            nonlocal held, size
            if rows:
                by_column = list(zip(*rows))
                page = pa.table([pa.array(by_column[i], kind) for i, (_, kind) in enumerate(kinds)], names=columns)
                if read is not None:
                    self._highest = _highest(self._highest, by_column[width], cursor_type)
                held.append(page)
                size += page.nbytes
            if held and (size >= _BATCH_BYTES or not rows):
                table_ = pa.concat_tables(held)
                held, size = [], 0
                yield Batch(stream=stream, rows=table_, extracted_at=datetime.now(timezone.utc), text=self.batch_text)

        order, page_filter, cursor_column, params = self._paging(
            schema_name, table, described, list(types.items()), read
        )
        if order is None:
            query = _build_extract_query(
                schema_name,
                table,
                cursor_column,
                bool(read and read.inclusive),
                select=select,
                mark=_mark(types.get(cursor_column or "")),
            )
            cur = self._cursor()
            try:
                cur.execute(query, *params)
                while True:
                    rows = cur.fetchmany(_BATCH_FETCH_SIZE)
                    if not rows:
                        break
                    yield from gathered(rows)
            finally:
                cur.close()
            yield from gathered([])
            return
        last = None
        while True:
            where, where_params = page_filter(last)
            query = _build_page_query(schema_name, table, order, where, select=select)
            # Each page fetched whole and its statement closed before it is handed on, as
            # _extract_pages does. A cancel between two pages finds no statement to stop, and
            # the executor looks only once a batch: no page is asked for after it.
            if self._canceled:
                raise RuntimeError("The read was canceled")
            cur = self._cursor()
            try:
                cur.execute(query, self._page_size, *where_params)
                rows = cur.fetchall()
            finally:
                cur.close()
            if rows:
                next_last = list(rows[-1][-len(order) :])
                if next_last == last:
                    raise RuntimeError(
                        f"paging {schema_name}.{table} made no progress past the last row's "
                        f"{', '.join(name for name, _, _ in order)}"
                    )
                last = next_last
                yield from gathered(rows)
            if len(rows) < self._page_size:
                break
        yield from gathered([])

    def _extract(self, stream: str, state: Read | None) -> Iterator[Record]:
        if isinstance(state, ChangeRead):
            yield from self._extract_changes(stream, state)
            return
        schema_name, table = self._locate(stream)
        described = self._describe(schema_name, table)
        columns = _read_columns(described)
        select_columns = self._select_columns(columns)
        self._check_watermark(schema_name, table, described, columns, state)
        if state and state.row_limit:
            yield from self._extract_capped(stream, schema_name, table, described, select_columns, state)
            return
        order, page_filter, cursor_column, params = self._paging(schema_name, table, described, columns, state)
        if order is not None:
            yield from self._extract_pages(stream, schema_name, table, order, select_columns, page_filter)
            return
        query = _build_extract_query(
            schema_name,
            table,
            cursor_column,
            bool(state and state.inclusive),
            columns=select_columns,
            mark=_mark(dict(columns).get(cursor_column or "")),
        )
        yield from self._extract_one_query(stream, query, params, _exact_columns(select_columns))

    def _check_watermark(self, schema_name: str, table: str, described, columns, state) -> None:
        if state and state.cursor_value is not None:
            column, value = state.cursor_column, state.cursor_value
            refused = PipelineConfigError(
                f"The watermark, {_kind(value)}, isn't a value of {schema_name}.{table}'s {column}"
            )
            try:
                bound = _cursor_param(value, _plain(dict(columns).get(column)))
            except ValueError:
                raise refused from None
            self._check_fits(described, [(column, bound)], refused)

    def _paging(self, schema_name: str, table: str, described, columns, state) -> tuple:
        # How an uncapped read goes: in pages, by (the order they are in, the filter of each), or
        # in one query, by (None, None, the cursor column its predicate names, its parameters).
        key = self._primary_key(schema_name, table)
        if state and state.cursor_value is not None:
            cursor_column = state.cursor_column
            watermark = _cursor_param(state.cursor_value, _plain(dict(columns).get(cursor_column)))
            inclusive = bool(state.inclusive)
            # Paged only when an index is in this order: without one every page was a scan of
            # the whole table and a sort (10 s a page at 5M rows, against 38 s for the one
            # query), where the index makes each page a seek.
            names = [cursor_column] + [k for k in key if k != cursor_column]
            order = self._order(names, described) if key else None
            if order is not None and self._has_index_ordered_by(schema_name, table, names):
                return order, _cursor_page_filter(order, inclusive, watermark), None, []
            log.warning(
                "%s.%s has no index on (%s); reading its rows past the watermark in one "
                "query, which holds a lock wherever it pauses while rows are written",
                schema_name,
                table,
                ", ".join(names),
            )
            return None, None, cursor_column, [watermark]
        order = self._order(key, described)
        if order is not None:
            return order, _key_page_filter(order), None, []
        log.warning(
            "%s.%s has no primary key that can be paged on; reading it in one query, "
            "which holds a lock wherever it pauses while rows are written",
            schema_name,
            table,
        )
        return None, None, None, []

    def _check_fits(self, described, checks, refused: PipelineConfigError) -> None:
        # A watermark, or a capped run's position, that its column can no longer take (its type
        # changed since) is the user's to fix, never retried; and SQL Server's own error quotes
        # the value, a row's, which goes out in alerts. So each (column, value bound as the read
        # binds it) is cast to the column's declared type first. A type the check can't name, or
        # cast to, leaves the read to go on as before.
        import pyodbc

        rows = {row[0]: row for row in described}
        cur = self._cursor()
        try:
            for column, bound in checks:
                row = rows.get(column)
                if bound is None or row is None:
                    continue
                target = _declared_type(row[1], row[2], row[3], row[4], row[5]) or row[1].lower()
                if not re.fullmatch(r"[a-z0-9_ ]+(\(\d+(,\d+)?\))?", target):
                    continue
                try:
                    fits = cur.execute(f"SELECT CASE WHEN TRY_CAST(? AS {target}) IS NULL THEN 0 ELSE 1 END", bound)
                    fit = fits.fetchone()[0]
                except pyodbc.ProgrammingError:
                    continue
                if not fit:
                    raise refused
        finally:
            cur.close()

    def _select_columns(self, columns, also=()) -> list:
        # What a read selects: only the columns the pipeline copies, when it names them, so a
        # wide nvarchar(max) it leaves out never crosses the wire to be dropped by the executor
        # (#263); else every column. Always by name: "*" leaves out a HIDDEN column (a temporal
        # table's period), which discover has, and which was then written as NULL.
        if self.copied_columns is not None:
            keep = {*self.copied_columns, *also}
            return [(name, dtype) for name, dtype in columns if name in keep]
        return columns

    def _extract_one_query(self, stream, query, params, exact: list[str]) -> Iterator[Record]:
        cur = self._cursor()
        try:
            cur.execute(query, *params)
            col_names = [d[0] for d in cur.description]
            while True:
                rows = cur.fetchmany(_FETCH_SIZE)
                if not rows:
                    break
                for row in rows:
                    yield Record(
                        stream=stream,
                        data=_with_exact(dict(zip(col_names, row)), exact),
                        extracted_at=datetime.now(timezone.utc),
                    )
        finally:
            cur.close()

    @staticmethod
    def _order(names: list[str], described) -> list | None:
        # The columns a read is paged on, with how each is compared; None when one of them
        # can't be compared exactly. Paged on the primary key (unique, NOT NULL), every row
        # is read exactly once.
        by_name = {row[0]: row for row in described}
        order = []
        for name in names:
            _, dtype, char_len, precision, scale, dt_precision, collation = by_name[name]
            cast = _key_cast(dtype, char_len, precision, scale, dt_precision, collation)
            if cast is None:
                return None
            order.append((name, dtype, cast))
        return order or None

    def _has_index_ordered_by(self, schema_name: str, table: str, names: list[str]) -> bool:
        # An index whose keys begin with `names`, all ascending, or all descending, which is read
        # backwards: one that mixes them has the rows in another order. A non-unique nonclustered index also
        # carries the clustered index's keys after its own, so on a table clustered on its
        # primary key an index on the cursor alone qualifies.
        cur = self._cursor()
        cur.execute(
            "SELECT i.index_id, i.type, i.is_unique, c.name, ic.is_descending_key FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(QUOTENAME(?) + '.' + QUOTENAME(?)) "
            "AND i.is_disabled = 0 AND i.has_filter = 0 AND i.is_hypothetical = 0 "
            "AND ic.key_ordinal > 0 "
            "ORDER BY i.index_id, ic.key_ordinal",
            schema_name,
            table,
        )
        indexes: dict = {}
        for index_id, kind, unique, column, descending in cur.fetchall():
            indexes.setdefault(index_id, (kind, unique, {}))[2][column] = bool(descending)
        cur.close()
        clustered: dict = next((cols for kind, _, cols in indexes.values() if kind == 1), {})
        for kind, unique, cols in indexes.values():
            keys = cols if kind == 1 or unique else {**cols, **{c: d for c, d in clustered.items() if c not in cols}}
            if list(keys)[: len(names)] == names and len({keys[n] for n in names}) == 1:
                return True
        return False

    def _extract_pages(self, stream, schema_name, table, order, select_columns, page_filter) -> Iterator[Record]:
        # Each page is fetched whole before any row is yielded. Yielding mid-statement let
        # SQL Server park the scan in ASYNC_NETWORK_IO, holding a page lock, for as long as
        # the worker spent writing a batch; a writer needing that page waited, and on a busy
        # table the read ended as a deadlock victim.
        last = None
        exact = _exact_columns(select_columns)
        while True:
            where, where_params = page_filter(last)
            query = _build_page_query(schema_name, table, order, where, columns=select_columns)
            cur = self._cursor()
            try:
                cur.execute(query, self._page_size, *where_params)
                col_names = [d[0] for d in cur.description][: -len(order)]
                rows = cur.fetchall()
            finally:
                cur.close()
            if not rows:
                return
            next_last = list(rows[-1][-len(order) :])
            if next_last == last:
                # Named by its columns: `last` is a row's key, and a failed run's message goes
                # out in alerts.
                raise RuntimeError(
                    f"paging {schema_name}.{table} made no progress past the last row's "
                    f"{', '.join(name for name, _, _ in order)}"
                )
            last = next_last
            for row in rows:
                yield Record(
                    stream=stream,
                    data=_with_exact(dict(zip(col_names, row)), exact),
                    extracted_at=datetime.now(timezone.utc),
                )
            if len(rows) < self._page_size:
                return

    def _tracked_versions(self, cur, stream: str) -> tuple[int, int]:
        # The database's change tracking version now, and the oldest the table's changes can
        # still be read from.
        schema_name, table = self._locate(stream)
        cur.execute(
            "SELECT CHANGE_TRACKING_CURRENT_VERSION(), CHANGE_TRACKING_MIN_VALID_VERSION(OBJECT_ID(?))",
            f"{_qi(schema_name)}.{_qi(table)}",
        )
        current, min_valid = cur.fetchone()
        if current is None or min_valid is None:
            # Turned off since the run's pre-flight checked it.
            raise PipelineConfigError(
                "; ".join(self.cdc_prerequisite_problems(stream)) or f"change tracking is off for {schema_name}.{table}"
            )
        return current, min_valid

    snapshot_by_batches = True

    def extract_snapshot(self, stream: str, columns: list[str], read: ChangeRead) -> Iterator[Batch]:
        yield from self._readable(stream, self._extract_snapshot(stream, columns))

    def _extract_snapshot(self, stream: str, columns: list[str]) -> Iterator[Batch]:
        # CHANGE_TRACKING with no version to read changes from: every row, as a full read's
        # batches. The version comes first, as before _extract_changes' rows, so a change made
        # during the read is read again next time.
        self._version = None
        self._full_snapshot = False
        cur = self._cursor()
        try:
            current, _ = self._tracked_versions(cur, stream)
        finally:
            cur.close()
        self._full_snapshot = True
        yield from self._extract_batches(stream, columns, None)
        self._version = current

    def _extract_changes(self, stream: str, state: ChangeRead) -> Iterator[Record]:
        # CHANGE_TRACKING: the rows changed since the checkpoint's version, or every row when it has
        # none or change tracking no longer holds what lies past it.
        schema_name, table = self._locate(stream)
        described = self._describe(schema_name, table)
        columns = _read_columns(described)
        key = self._primary_key(schema_name, table)
        prior = (state.checkpoint or {}).get("version")
        self._version = None
        self._full_snapshot = False
        # Every step in one snapshot transaction, as Microsoft's guidance has it: the cleanup can't
        # remove a change between the version check and the read, and no change past the version
        # read is seen. A snapshot read takes no row or page locks, so rows are handed on as they
        # arrive; a writer never waits on a read paused while the worker writes. The transaction
        # must start in snapshot isolation, and with autocommit off the driver has one open before
        # any statement runs (SQL Server then refuses the read, error 3951), so it is begun by hand
        # with autocommit on.
        self._conn.commit()
        self._conn.autocommit = True
        cur = self._cursor()
        try:
            cur.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
            cur.execute("BEGIN TRANSACTION")
            current, min_valid = self._tracked_versions(cur, stream)
            # A version past the current one is from before the database was restored from a backup:
            # what the destination holds can't be reconciled by changes.
            if isinstance(prior, int) and min_valid <= prior <= current:
                # The copied columns, and the table's key, which the join and a delete need
                # whether or not the pipeline copies all of it.
                changed = self._select_columns(columns, also=key)
                cur.execute(_build_changes_query(schema_name, table, key, changed), prior)
                width = len(key)
                names = [column for column, _ in changed]
                exact = _exact_columns(changed)
                while True:
                    rows = cur.fetchmany(_FETCH_SIZE)
                    if not rows:
                        break
                    for row in rows:
                        operation, present = row[0], row[1 + width]
                        if operation == "D" or not present:
                            data = _with_exact(dict(zip(key, row[1 : 1 + width])), exact)
                            op = Operation.DELETE
                        else:
                            data = _with_exact(dict(zip(names, row[2 + width :])), exact)
                            op = Operation.INSERT if operation == "I" else Operation.UPDATE
                        yield Record(stream=stream, data=data, extracted_at=datetime.now(timezone.utc), operation=op)
                cur.execute("COMMIT TRANSACTION")
                self._version = current
                return
            cur.execute("COMMIT TRANSACTION")
        finally:
            cur.close()
            reset = self._conn.cursor()
            reset.execute("IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION")
            reset.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            reset.close()
            self._conn.autocommit = False
        # No position, or one change tracking has cleaned up past or not reached: every row, read as
        # a full read is. The version comes first, so a change made during the read is read again next time.
        if prior is not None:
            log.warning(
                "%s.%s: change tracking no longer holds the changes after version %s; reading every row",
                schema_name,
                table,
                prior,
            )
        self._full_snapshot = True
        order = self._order(key, described)
        select_columns = self._select_columns(columns)
        if order is not None:
            rows = self._extract_pages(stream, schema_name, table, order, select_columns, _key_page_filter(order))
        else:
            rows = self._extract_one_query(
                stream,
                _build_extract_query(schema_name, table, None, False, columns=select_columns),
                [],
                _exact_columns(select_columns),
            )
        for record in rows:
            record.operation = Operation.INSERT
            yield record
        self._version = current

    def checkpoint(self) -> dict | None:
        return None if self._version is None else {"version": self._version}

    def extracted_full_snapshot(self) -> bool:
        return self._full_snapshot

    def cdc_prerequisite_problems(self, stream: str) -> list[str]:
        schema_name, table = self._locate(stream)
        name = f"{_qi(schema_name)}.{_qi(table)}"
        cur = self._cursor()
        # Each read only as the source user can see it: CHANGE_TRACKING_CURRENT_VERSION() is NULL
        # while the database isn't tracked, and the database connected to is always in
        # sys.databases.
        cur.execute(
            "SELECT DB_NAME(), USER_NAME(), CHANGE_TRACKING_CURRENT_VERSION(), "
            "(SELECT snapshot_isolation_state FROM sys.databases WHERE database_id = DB_ID()), "
            "OBJECTPROPERTY(OBJECT_ID(?), 'IsUserTable'), "
            "(SELECT COUNT(*) FROM sys.change_tracking_tables WHERE object_id = OBJECT_ID(?)), "
            "HAS_PERMS_BY_NAME(?, 'OBJECT', 'VIEW CHANGE TRACKING')",
            name,
            name,
            name,
        )
        database, user, version, snapshot, is_table, tracked, can_view = cur.fetchone()
        cur.close()
        problems = []
        if version is None:
            problems.append(
                f"change tracking is off for database {database}. Turn it on with: "
                f"ALTER DATABASE {_qi(database)} SET CHANGE_TRACKING = ON "
                f"(CHANGE_RETENTION = {_CHANGE_RETENTION}, AUTO_CLEANUP = ON)"
            )
        if snapshot != 1:
            problems.append(
                f"snapshot isolation is off for database {database}, and change tracking reads its "
                f"changes in a snapshot transaction. Allow it with: "
                f"ALTER DATABASE {_qi(database)} SET ALLOW_SNAPSHOT_ISOLATION ON"
            )
        if is_table != 1:
            problems.append(
                f"{schema_name}.{table} is a view, and change tracking tracks only tables: read its table"
                if is_table == 0
                else f"{schema_name}.{table} was not found"
            )
            return problems
        if not self._primary_key(schema_name, table):
            problems.append(
                f"{schema_name}.{table} has no primary key, which change tracking needs. Add one with: "
                f"ALTER TABLE {name} ADD CONSTRAINT {_qi('PK_' + table)} PRIMARY KEY (<key columns>)"
            )
        if not tracked:
            problems.append(
                f"change tracking is off for table {schema_name}.{table}. Turn it on with: "
                f"ALTER TABLE {name} ENABLE CHANGE_TRACKING"
            )
        if can_view != 1:
            problems.append(
                f"the source user {user} can't read the changes to {schema_name}.{table}. Allow it with: "
                f"GRANT VIEW CHANGE TRACKING ON {name} TO {_qi(user)}"
            )
        return problems

    @classmethod
    def row_cap_problem(cls, read_options: dict) -> str | None:
        return None

    def resume_position(self) -> dict | None:
        return self._resume

    def _extract_capped(self, stream, schema_name, table, described, select_columns, state) -> Iterator[Record]:
        # At most row_limit rows in (cursor, key) order, NULL cursors first, strictly after the
        # bookmark the last capped run stopped at, else from the watermark. In pages when an
        # index is in this order (each a seek); without one, one query, which scans and sorts
        # the rows past the bookmark and holds a lock wherever it pauses, as the unpaged read does.
        cursor = state.cursor_column
        names = [cursor] + [k for k in state.key_columns or [] if k != cursor]
        order = self._order(names, described)
        if order is None:
            raise PipelineConfigError(
                f"{schema_name}.{table} can't be read in capped runs: one of {', '.join(names)} has a type "
                f"that can't be compared exactly"
            )
        types = {name: dtype for name, dtype, _ in order}
        watermark = state.cursor_value
        watermark = None if watermark is None else _cursor_param(watermark, types[cursor])
        page_filter = _capped_page_filter(order, bool(state.inclusive), watermark)
        resume = state.resume
        last = None
        if resume is not None:
            # The bookmark as the page reported it: exact text for the fractional types, bound as
            # the pager binds it (back through a datetime, .1234567 is .123456 and the run reads
            # the same rows again, forever); the rest as a watermark is. Checked as the watermark
            # is: a key column whose type changed can't take it.
            values = [resume["cursor"], *resume["key"]]
            refused = PipelineConfigError(
                f"Where the last capped run stopped ({', '.join(_kind(v) for v in values)}) isn't a value of "
                f"{schema_name}.{table}'s {', '.join(names)}: restart the pipeline from the beginning"
            )
            try:
                last = [
                    v if v is None or types[n].lower() in _FRACTIONAL_KEY_TYPES else _cursor_param(v, types[n])
                    for n, v in zip(names, values)
                ]
            except ValueError:
                raise refused from None
            self._check_fits(described, list(zip(names, last)), refused)
        limit = state.row_limit
        exact = _exact_columns(select_columns)
        paged = self._has_index_ordered_by(schema_name, table, names)
        if not paged:
            log.warning(
                "%s.%s has no index on (%s); each capped run scans and sorts the rows past where the last one stopped",
                schema_name,
                table,
                ", ".join(names),
            )
        count = 0
        while count < limit:
            size = min(self._page_size, limit - count) if paged else limit - count
            where, where_params = page_filter(last)
            query = _build_page_query(schema_name, table, order, where, columns=select_columns)
            cur = self._cursor()
            batches: Iterable[list]
            if paged:
                # Fetched whole and closed before a row is yielded, as _extract_pages does.
                try:
                    cur.execute(query, size, *where_params)
                    col_names = [d[0] for d in cur.description][: -len(order)]
                    rows = cur.fetchall()
                finally:
                    cur.close()
                batches = [rows]
            else:
                cur.execute(query, size, *where_params)
                col_names = [d[0] for d in cur.description][: -len(order)]
                batches = iter(partial(cur.fetchmany, _FETCH_SIZE), [])
            read = 0
            try:
                for rows in batches:
                    for row in rows:
                        read += 1
                        last = list(row[-len(order) :])
                        yield Record(
                            stream=stream,
                            data=_with_exact(dict(zip(col_names, row)), exact),
                            extracted_at=datetime.now(timezone.utc),
                        )
            finally:
                if not paged:
                    cur.close()
            count += read
            if read < size:
                break
        self._resume = {"cursor": last[0], "key": last[1:]} if count >= limit and last is not None else None

    declares_keys = True

    def unique_keys(self, stream: str) -> list[list[str]] | None:
        schema_name, table = self._locate(stream)
        cur = self._cursor()
        cur.execute(
            "SELECT TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ?",
            schema_name,
            table,
        )
        row = cur.fetchone()
        if row is None or row[0] != "BASE TABLE":
            cur.close()
            return None  # view/missing — can't structurally verify
        # Enabled, non-filtered unique indexes (PK + UNIQUE constraints/indexes), key columns
        # only: a disabled index enforces nothing, and included columns aren't keys. The
        # name is QUOTENAME'd so a dot in it isn't read as a schema separator.
        cur.execute(
            "SELECT i.index_id, c.name FROM sys.indexes i "
            "JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id "
            "JOIN sys.columns c ON c.object_id = i.object_id AND c.column_id = ic.column_id "
            "WHERE i.object_id = OBJECT_ID(QUOTENAME(?) + '.' + QUOTENAME(?)) "
            "AND i.is_unique = 1 AND i.has_filter = 0 AND i.is_disabled = 0 "
            "AND ic.is_included_column = 0 "
            "ORDER BY i.is_primary_key DESC, i.name, ic.key_ordinal",
            schema_name,
            table,
        )
        by_index: dict = {}
        for index_id, col in cur.fetchall():
            by_index.setdefault(index_id, []).append(col)
        cur.close()
        return list(by_index.values())

    def _cursor(self):
        # Every statement runs on the newest cursor, which is the one cancel() interrupts.
        self._last_cursor = GuardedCursor(self._conn.cursor(), self._cursor_lock)
        return self._last_cursor

    def cancel(self) -> None:
        # pyodbc's Cursor.cancel is SQLCancel, made to be called from another thread while
        # the statement runs there; the blocked fetch then raises.
        self._canceled = True
        cur = self._last_cursor
        if cur is not None:
            cur.cancel()

    def close(self) -> None:
        if self._conn is not None:
            with self._cursor_lock:
                self._conn.close()
            self._conn = None
