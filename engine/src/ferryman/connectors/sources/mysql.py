import json
import re
import socket
import ssl
import struct
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from ferryman.connectors.base import (
    FAILED,
    NOT_CHECKED,
    PASSED,
    AccessCheck,
    BaseSource,
    ChangeRead,
    IncrementalRead,
    JsonText,
    Read,
    ServerText,
    SourceSchema,
)
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, Endpoint, check_endpoint
from ferryman.connectors.json_values import _kind
from ferryman.enums import Operation, ReadStrategy
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch, Record

_FETCH_SIZE = 1000
# A read by batches: how many rows are fetched and made columns of at once, and about how many
# bytes of them are handed over as one batch.
_TEXT_FETCH_SIZE = 10_000
_BATCH_BYTES = 8 << 20
# A batch CDC run reads the binary log up to where it ended when the run began. The deadline only
# bounds a run on a server writing faster than it reads; such a run checkpoints the last whole
# transaction it received and the next run resumes there.
_CDC_DRAIN_TIMEOUT = 900.0
# The server ends a statement whose client stops reading for this long (60 seconds by default):
# a read waits while the destination writes each batch.
_NET_WRITE_TIMEOUT = 3600
_SYSTEM_DATABASES = ("information_schema", "mysql", "performance_schema", "sys")
_SSL_MODES = ("disabled", "preferred", "required", "verify-ca", "verify-identity")
# Errors a statement meets in a value it holds, never in the connection: the invalid-JSON family
# (ER_INVALID_JSON_TEXT to ER_INVALID_JSON_VALUE_FOR_CAST) beside what the driver calls a DataError.
_VALUE_ERRORS = frozenset(range(3140, 3158))
_ER_PARSE_ERROR = 1064
_ER_BINLOG_GONE = 1236
_ER_ACCESS = frozenset({1044, 1045, 1142, 1227})
# Events the binary log's reader has no decoder for and passes over: MySQL's compressed transaction
# (TRANSACTION_PAYLOAD_EVENT) and MariaDB's compressed statements and rows (log_bin_compress).
_COMPRESSED_EVENTS = frozenset({40, *range(165, 172)})
_DML = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE", "LOAD", "WITH"})

_INTEGERS = {"tinyint": "smallint", "smallint": "smallint", "mediumint": "integer", "int": "integer"}
_UNSIGNED = {"tinyint": "smallint", "smallint": "integer", "mediumint": "integer", "int": "bigint"}
_TEXT_TYPES = frozenset({"tinytext", "text", "mediumtext", "longtext", "enum", "set", "inet4", "inet6"})
_BINARY_TYPES = frozenset(
    {"binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob", "bit", "geometry", "point"}
    | {"linestring", "polygon", "multipoint", "multilinestring", "multipolygon", "geometrycollection", "geomcollection"}
)
# The types a read by batches hands over, as the server's own text of each value: those whose
# record is that very text, or the one value the driver's converter reads from it. Bytes are
# selected as their hex (HEX). Not a BIT, whose hex has no leading zero, nor a type gained since.
_HEXED = _BINARY_TYPES - {"bit"}
_TEXT_READ = (
    frozenset(_INTEGERS)
    | frozenset({"bigint", "year", "decimal", "numeric", "float", "double", "real", "varchar", "char", "json"})
    | frozenset({"date", "datetime", "timestamp", "time", "uuid"})
    | _TEXT_TYPES
    | _HEXED
)
# Those a record carries as the very text a batch holds.
_STR_READ = frozenset({"varchar", "char", "json", "uuid"}) | _TEXT_TYPES
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", re.ASCII)
_CLOCK = re.compile(r"-?\d{1,3}:\d{2}:\d{2}(\.\d{1,6})?", re.ASCII)
_SET_MEMBER = re.compile(r"'((?:[^']|'')*)'")


def _mysql_to_pg_type(data_type: str, column_type: str, char_len, precision, scale) -> str:
    # SourceSchema types are canonical Postgres names, which the destinations build their DDL
    # from. Each MySQL type becomes the narrowest one that holds every value it can.
    t = data_type.lower()
    unsigned = "unsigned" in column_type.lower()
    if t in _INTEGERS:
        return _UNSIGNED[t] if unsigned else _INTEGERS[t]
    if t == "bigint":
        return "numeric(20,0)" if unsigned else "bigint"
    if t == "year":
        return "smallint"
    if t in ("decimal", "numeric"):
        return f"numeric({precision},{scale or 0})" if precision is not None else "numeric"
    if t == "float":
        return "real"
    if t in ("double", "real"):
        return "double precision"
    if t in ("varchar", "char"):
        # A char(n) too: MySQL reads it without its padding, where Postgres's character(n) pads.
        return f"character varying({char_len})" if char_len else "text"
    if t in _TEXT_TYPES:
        return "text"
    if t == "json":
        return "jsonb"
    if t == "date":
        return "date"
    if t == "datetime":
        return "timestamp without time zone"
    if t == "timestamp":
        return "timestamp with time zone"
    if t == "time":
        return "time without time zone"
    if t == "uuid":
        return "uuid"
    if t in _BINARY_TYPES:
        return "bytea"
    return "text"


def _qi(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _qf(name: str) -> str:
    # A quoted name in a statement the driver formats its values into: a % of its own is doubled.
    return _qi(name).replace("%", "%%")


def _selected(name: str, data_type: str) -> str:
    # The server writes a FLOAT with six digits, another number than it holds: as a double it
    # writes every digit, the value the binary log carries and a watermark compares with.
    return f"({_qf(name)} + 0e0)" if data_type == "float" else _qf(name)


def _clock_value(value: timedelta):
    # MySQL's TIME is a span from -838:59:59 to 838:59:59. Within a day it is a time of day; past
    # one, or negative, Python's time can't hold it and it keeps the server's text.
    if timedelta(0) <= value < timedelta(days=1):
        return (datetime.min + value).time()
    total = abs(value)
    seconds = total.days * 86400 + total.seconds
    text = f"{'-' if value < timedelta(0) else ''}{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
    if total.microseconds:
        text += f".{total.microseconds:06d}"
    return ServerText(text)


def _plain(value):
    # A JSON document as the binary log's reader decodes it: its text as bytes, in dicts and lists.
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, dict):
        return {_plain(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (Decimal, int, float, str)) or value is None:
        return value
    return str(value)


def _log_json(value) -> str:
    # A document from the binary log, spaced as the server writes one to a query. Written by hand:
    # json.dumps has no way to keep a Decimal a number, and a float of it is another number.
    if isinstance(value, dict):
        return (
            "{" + ", ".join(f"{json.dumps(str(k), ensure_ascii=False)}: {_log_json(v)}" for k, v in value.items()) + "}"
        )
    if isinstance(value, list):
        return "[" + ", ".join(_log_json(v) for v in value) + "]"
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else json.dumps(str(value))
    return json.dumps(value, ensure_ascii=False)


class _Column:
    # One column as information_schema describes it, and how a value read from it becomes the
    # value its canonical type says: the same from a query and from the binary log.
    def __init__(self, name, data_type, column_type, char_len, precision, scale, nullable) -> None:
        self.name = name
        self.data_type = data_type.lower()
        self.column_type = column_type
        self.char_len = char_len
        self.nullable = nullable
        self.canonical = _mysql_to_pg_type(data_type, column_type, char_len, precision, scale)
        self.members = (
            [m.replace("''", "'") for m in _SET_MEMBER.findall(column_type)] if self.data_type == "set" else []
        )

    def read(self, value):
        # From a query, as the driver returns it.
        t = self.data_type
        if value is None:
            return None
        if t in ("date", "datetime", "timestamp") and isinstance(value, str):
            # A zero date, which no Python date holds.
            return ServerText(value)
        if t == "timestamp":
            return value.replace(tzinfo=timezone.utc)
        if t == "time":
            return _clock_value(value) if isinstance(value, timedelta) else ServerText(str(value))
        if t == "json":
            return JsonText(value)
        if self.canonical == "bytea" and isinstance(value, str):
            return value.encode("utf-8")
        if isinstance(value, int) and self.canonical.startswith("numeric"):
            # An unsigned bigint, past what bigint holds.
            return Decimal(value)
        return value

    def logged(self, value):
        # From a row event, as the binary log's reader decodes it, into what read() returns.
        t = self.data_type
        if value is None:
            return None
        if t == "year" and value == 1900:
            # The reader adds 1900 to the stored byte, and a YEAR is 0 or 1901 to 2155: this is 0.
            return 0
        if t == "bit" and isinstance(value, str):
            return int(value, 2).to_bytes((len(value) + 7) // 8, "big")
        if t == "set" and isinstance(value, (set, frozenset)):
            return ",".join(m for m in self.members if m in value)
        if t == "binary" and isinstance(value, bytes) and self.char_len:
            # The log drops a fixed-length value's trailing zero bytes; a query returns them.
            return value.ljust(self.char_len, b"\x00")
        if t == "json" and not isinstance(value, str):
            return JsonText(_log_json(_plain(value)))
        if t == "uuid" and isinstance(value, bytes) and len(value) == 16:
            # MariaDB's uuid: the log carries its sixteen bytes, a query its text.
            return str(uuid.UUID(bytes=value))
        if self.canonical == "text" and isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        return self.read(value)

    def mark(self, value):
        # A watermark, or a capped run's position, as the read binds it: the stored JSON value back
        # as a value of this column's type. ValueError when it is none (the column's type changed
        # since), which the caller turns into a configuration error naming only its kind.
        t = self.data_type
        if isinstance(value, bool):
            raise ValueError
        if t in _INTEGERS or t in ("bigint", "year", "decimal", "numeric", "float", "double", "real"):
            if isinstance(value, str) and _NUMBER.fullmatch(value):
                try:
                    value = Decimal(value)
                except InvalidOperation:
                    raise ValueError from None
            elif not isinstance(value, (int, float)):
                raise ValueError
            if t == "float":
                # The column's own nearest value: one saved as the server's six digits is another.
                try:
                    return struct.unpack("f", struct.pack("f", value))[0]
                except OverflowError:
                    return value
            return value
        if not isinstance(value, str):
            raise ValueError
        if t == "date":
            return date.fromisoformat(value)
        if t in ("datetime", "timestamp"):
            at = datetime.fromisoformat(value)
            return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at
        if t == "time":
            if not _CLOCK.fullmatch(value):
                raise ValueError
            return value
        if self.canonical == "bytea":
            if not value.startswith("\\x"):
                raise ValueError
            return bytes.fromhex(value[2:])
        return value


def _position(file: str, pos: int) -> tuple[int, int]:
    # A place in the binary log, ordered: the files are numbered in the order they were written.
    return int(file.rsplit(".", 1)[-1]), pos


# A name in backticks, in double quotes (under ANSI_QUOTES; a syntax error otherwise) or bare.
_IDENT = r"(?:`((?:[^`]|``)+)`|\"((?:[^\"]|\"\")+)\"|([A-Za-z0-9_$\u0080-￿]+))"
_TRUNCATE = re.compile(
    rf"\s*TRUNCATE\s+(?:TABLE\s+)?{_IDENT}(?:\s*\.\s*{_IDENT})?(?:\s+(?:WAIT\s+\d+|NOWAIT))?\s*;?\s*$",
    re.IGNORECASE,
)
_EXECUTED_COMMENT = re.compile(r"M?!\d*")


def _without_comments(query: str, strings: bool = True) -> str:
    # A logged statement with its comments taken out, each leaving a space; a quoted name or string
    # is kept whole, whatever it holds. A comment the server runs (/*! ... */) leaves its words.
    out = []
    i, n = 0, len(query)
    while i < n:
        ch = query[i]
        if ch in "`'\"":
            j = i + 1
            while j < n:
                if query[j] == "\\" and ch != "`":
                    j += 2
                    continue
                if query[j] == ch:
                    if query[j + 1 : j + 2] != ch:
                        break
                    j += 1
                j += 1
            # Without its strings, for a search of the names in it: a value is no table.
            out.append(query[i : j + 1] if strings or ch != "'" else "''")
            i = j + 1
        elif query.startswith("/*", i):
            end = query.find("*/", i + 2)
            end = n if end < 0 else end
            body = query[i + 2 : end]
            run = _EXECUTED_COMMENT.match(body)
            out.append(f" {body[run.end() :]} " if run else " ")
            i = end + 2
        elif ch == "#" or (query.startswith("--", i) and query[i + 2 : i + 3] in ("", " ", "\t", "\n", "\r")):
            end = query.find("\n", i)
            i = n if end < 0 else end
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _truncated(query: str, default_schema: str) -> tuple[str, str] | None:
    # The (database, table) a logged statement truncates, or None for any other statement.
    m = _TRUNCATE.match(_without_comments(query))
    if m is None:
        return None
    return _named(m, default_schema)


def _named(m: re.Match, default_schema: str) -> tuple[str, str]:
    # The (database, table) that a match of one name, or of two joined by a dot, gives.
    names = [
        tick.replace("``", "`") if tick is not None else double.replace('""', '"') if double is not None else bare
        for tick, double, bare in ((m[1], m[2], m[3]), (m[4], m[5], m[6]))
    ]
    if names[1] is None:
        return default_schema, cast(str, names[0])
    return cast(str, names[0]), names[1]


_NAMES = re.compile(rf"{_IDENT}(?:\s*\.\s*{_IDENT})?")
_REPLACES = re.compile(
    r"\s*(?:RENAME\s+TABLE\b|DROP\s+(?:TABLE|DATABASE|SCHEMA)\b|CREATE\s+OR\s+REPLACE\s+TABLE\b"
    r"|ALTER\s+(?:ONLINE\s+)?(?:IGNORE\s+)?TABLE\b.*?(?:\bRENAME\s+(?!COLUMN\b|INDEX\b|KEY\b)"
    r"|\b(?:DROP|TRUNCATE|EXCHANGE|CONVERT)\s+PARTITION\b|\bCONVERT\s+TABLE\b|\bIMPORT\s+(?:PARTITION\b.*?\s)?TABLESPACE\b))",
    re.IGNORECASE | re.DOTALL,
)
_DROPS_DATABASE = re.compile(r"\s*DROP\s+(?:DATABASE|SCHEMA)\b", re.IGNORECASE)


def _replaced(query: str, default_schema: str) -> set[tuple[str | None, str]]:
    # The (database, table) names a logged statement may have put other rows under, or taken rows
    # from, without logging them: a rename, a drop, a partition dropped, emptied or exchanged. A
    # dropped database is named (None, database). Empty for any other statement; a word of the
    # statement's own may be among the names.
    statement = _without_comments(query, strings=False)
    if not _REPLACES.match(statement):
        return set()
    names = {_named(m, default_schema) for m in _NAMES.finditer(statement)}
    return {(None, table) for _, table in names} if _DROPS_DATABASE.match(statement) else set(names)


def _loads_into(event, names_table: re.Pattern) -> bool:
    # Whether a logged LOAD DATA names the table. The reader decodes the event's header and leaves
    # its statement in the packet, after the status variables and the default database; a statement
    # that can't be had counts as naming it.
    try:
        event.packet.read(event.status_vars_length)
        event.packet.read(event.schema_length + 1)
        statement = event.packet.read(event.event_size - 26 - event.status_vars_length - event.schema_length - 1)
    except Exception:
        return True
    return names_table.search(_without_comments(statement.decode("utf-8", "replace"), strings=False)) is not None


class MySqlSource(BaseSource):
    name = "mysql"
    display_name = "MySQL / MariaDB"
    supported_strategies = [ReadStrategy.FULL_LOAD, ReadStrategy.INCREMENTAL, ReadStrategy.CDC]
    database_settings = {"host": None, "port": 3306}
    namespace_key = "database"
    namespace_label = "Database"
    cdc_prerequisites = [
        "The binary log on (log_bin), written by row: binlog_format = ROW.",
        "Whole rows and their column names in it: binlog_row_image = FULL and binlog_row_metadata = FULL "
        "(MySQL 8.0.14 or MariaDB 10.5 and later).",
        "The binary log not compressed: binlog_transaction_compression (MySQL) and log_bin_compress (MariaDB) off.",
        "A source user with REPLICATION SLAVE and REPLICATION CLIENT: GRANT REPLICATION SLAVE, "
        "REPLICATION CLIENT ON *.* TO [user].",
        "No foreign key on the table with CASCADE or SET NULL: the binary log doesn't hold the changes it makes, "
        "except on MySQL 9.6 and later with innodb_native_foreign_keys off.",
        "The binary log kept longer than the pipeline's longest gap between runs "
        "(binlog_expire_logs_seconds): a run that finds its place gone reads the whole table again.",
    ]
    config_schema = {
        "type": "object",
        "properties": {
            "host": {
                "type": "string",
                "title": "Host",
                "examples": ["db.internal"],
                "description": "Hostname or IP address.",
            },
            "port": {
                "type": "integer",
                "title": "Port",
                "minimum": 1,
                "maximum": 65535,
                "examples": [3306],
                "x-pair": True,
                "description": "Defaults to 3306.",
                "x-width": "short",
            },
            "database": {
                "type": "string",
                "title": "Database",
                "examples": ["app"],
                "description": "Database to read tables from. Leave empty to choose one per pipeline.",
            },
            "sslmode": {
                "type": "string",
                "title": "SSL mode",
                "enum": list(_SSL_MODES),
                "x-pair": True,
                "description": (
                    "How strictly the connection is encrypted. Default is preferred: encrypted when the "
                    "server offers it. verify-ca and verify-identity check the server's certificate against "
                    "the certificates Ferryman's host trusts."
                ),
            },
            "user": {
                "type": "string",
                "title": "User",
                "x-group": "credentials",
            },
            "password": {
                "type": "string",
                "title": "Password",
                "x-secret": True,
                "description": "Stored encrypted; never returned.",
            },
        },
        "required": ["host", "user"],
        "additionalProperties": False,
    }

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        self._config: Any = None
        self._endpoint = cast(Endpoint, None)
        self._database: str | None = None
        self._maria = False
        self._thread_id: int | None = None
        self._reader: Any = None
        self._canceled = threading.Event()
        self._position: dict | None = None
        self._full_snapshot = False
        self._resume: dict | None = None
        # A connection whose driver converts nothing, opened by the first read by batches, and the
        # highest cursor value that read handed over.
        self._text_conn: Any = None
        self._text_thread_id: int | None = None
        self._highest: Any = None

    # Connecting ----------------------------------------------------------------------------------

    def _ssl_context(self) -> ssl.SSLContext | None:
        mode = self._config.get("sslmode") or "preferred"
        if mode in ("disabled", "preferred"):
            return None
        context = ssl.create_default_context()
        context.check_hostname = mode == "verify-identity"
        context.verify_mode = ssl.CERT_NONE if mode == "required" else ssl.CERT_REQUIRED
        return context

    def _open(self, **kwargs):
        # A connection to the address check_endpoint passed, never to the name resolved again: the
        # driver takes the socket, and the name still goes into the certificate check.
        import pymysql

        c = self._config
        mode = c.get("sslmode") or "preferred"
        kwargs.pop("host", None)
        kwargs.pop("port", None)
        if "db" in kwargs:
            # The binary log's reader still passes the driver's old name for it.
            kwargs["database"] = kwargs.pop("db")
        settings: dict = {
            "user": c["user"],
            "password": c.get("password") or "",
            "charset": "utf8mb4",
            "autocommit": True,
            "connect_timeout": CONNECT_TIMEOUT_SECONDS,
            **kwargs,
            # Bounds the sign-in: the driver puts its read timeout on the socket before the greeting.
            "read_timeout": CONNECT_TIMEOUT_SECONDS,
            "host": c["host"],
            "port": c.get("port", 3306),
            "defer_connect": True,
        }
        context = self._ssl_context()
        if context is not None:
            settings["ssl"] = context
        elif mode == "disabled":
            settings["ssl_disabled"] = True
        conn = pymysql.connect(**settings)
        sock = socket.create_connection((self._endpoint.address, settings["port"]), CONNECT_TIMEOUT_SECONDS)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            conn.connect(sock)
        except BaseException:
            sock.close()
            raise
        # Signed in: a query, or a wait on the binary log, takes as long as it takes. The driver
        # puts this on the socket before its next read.
        conn._read_timeout = None
        return conn

    def connect(self, config: dict) -> None:
        import pymysql

        self._endpoint = check_endpoint(config["host"], config.get("port", 3306))
        self._config = config
        self._database = config.get("database") or None
        try:
            self._conn = self._open()
        except pymysql.err.OperationalError as exc:
            if exc.args and exc.args[0] in _ER_ACCESS:
                # The server's words name the user and the host it saw, never the password.
                raise PipelineConfigError(f"MySQL refused the sign-in: {exc.args[1]}") from None
            raise
        self._maria = "mariadb" in self._conn.get_server_info().lower()
        self._thread_id = self._conn.thread_id()
        self._in_utc(self._conn)

    @staticmethod
    def _in_utc(conn) -> None:
        with conn.cursor() as cur:
            # Every TIMESTAMP is read in UTC, whatever the server's zone, as the binary log holds it.
            cur.execute("SET time_zone = '+00:00', net_write_timeout = %s", (_NET_WRITE_TIMEOUT,))

    def _query(self, statement: str, params=None) -> list[tuple]:
        with self._conn.cursor() as cur:
            cur.execute(statement, params)
            return list(cur.fetchall())

    def _locate(self, stream: str) -> tuple[str, str]:
        # A stream is a bare table name in the connection's (or the pipeline's) database; a dot is
        # part of the name.
        if not self._database:
            raise PipelineConfigError("No database is set on the connection or the pipeline")
        return self._database, stream

    def access_checks(self) -> list[AccessCheck]:
        database = self._database
        if not database:
            return [
                AccessCheck(
                    "May use its database",
                    NOT_CHECKED,
                    "No database is set: what it may do in one is checked when a pipeline names it.",
                )
            ]
        use = f"May use database {database}"
        then = f"May read the tables in database {database}"
        [(user,)] = self._query("SELECT CURRENT_USER()")
        if not self._query("SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (database,)):
            name, _, host = user.rpartition("@")
            return [
                AccessCheck(
                    use,
                    FAILED,
                    f"Database {database} does not exist, or {user} has no privilege in it.",
                    f"GRANT SELECT ON {_qi(database)}.* TO '{name}'@'{host}';",
                ),
                AccessCheck(then, NOT_CHECKED, f"It can't be asked without a privilege in database {database}."),
            ]
        [(tables,)] = self._query("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = %s", (database,))
        # MySQL lists a table for any privilege on it, and has no function that says which: what a
        # pipeline may read is its own check, when it reads the table's columns.
        return [
            AccessCheck(use, PASSED),
            AccessCheck(
                then,
                NOT_CHECKED,
                f"{user} sees {tables:,} tables in database {database}; MySQL can't be asked which it may "
                "read without reading them.",
            ),
        ]

    # Discovery -----------------------------------------------------------------------------------

    def list_namespaces(self) -> list[str]:
        marks = ", ".join(["%s"] * len(_SYSTEM_DATABASES))
        return [
            name
            for (name,) in self._query(
                f"SELECT schema_name FROM information_schema.schemata WHERE schema_name NOT IN ({marks}) "
                "ORDER BY schema_name",
                _SYSTEM_DATABASES,
            )
        ]

    def list_streams(self) -> list[str]:
        if not self._database:
            return []
        return [
            name
            for (name,) in self._query(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW') ORDER BY table_name",
                (self._database,),
            )
        ]

    def _describe(self, database: str, table: str) -> list[_Column]:
        return [
            _Column(name, data_type, column_type, char_len, precision, scale, nullable == "YES")
            for name, data_type, column_type, char_len, precision, scale, nullable in self._query(
                "SELECT column_name, data_type, column_type, character_maximum_length, numeric_precision, "
                "numeric_scale, is_nullable FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                (database, table),
            )
        ]

    def _is_table(self, database: str, table: str) -> bool | None:
        # True for a base table, False for a view, None for neither.
        rows = self._query(
            "SELECT table_type FROM information_schema.tables WHERE table_schema = %s AND table_name = %s",
            (database, table),
        )
        return rows[0][0] == "BASE TABLE" if rows else None

    def discover(self, stream: str) -> SourceSchema:
        database, table = self._locate(stream)
        columns = self._describe(database, table)
        key = [
            name
            for (name,) in self._query(
                "SELECT column_name FROM information_schema.statistics "
                "WHERE table_schema = %s AND table_name = %s AND index_name = 'PRIMARY' ORDER BY seq_in_index",
                (database, table),
            )
        ]
        return SourceSchema(
            stream=stream,
            columns={c.name: c.canonical for c in columns},
            not_null={c.name for c in columns if not c.nullable},
            primary_key=key,
        )

    declares_keys = True

    def unique_keys(self, stream: str) -> list[list[str]] | None:
        database, table = self._locate(stream)
        if not self._is_table(database, table):
            return None
        indexes: dict[str, list] = {}
        for index, column in self._query(
            "SELECT index_name, column_name FROM information_schema.statistics "
            "WHERE table_schema = %s AND table_name = %s AND non_unique = 0 "
            "ORDER BY index_name <> 'PRIMARY', index_name, seq_in_index",
            (database, table),
        ):
            indexes.setdefault(index, []).append(column)
        # An index on an expression has a part with no column: it proves nothing about columns.
        return [cols for cols in indexes.values() if None not in cols]

    def replica_identity_columns(self, stream: str) -> set[str] | None:
        # Under binlog_row_image = FULL, a prerequisite, a delete carries the whole row.
        database, table = self._locate(stream)
        if not self._is_table(database, table):
            return None
        return {c.name for c in self._describe(database, table)}

    # Reading -------------------------------------------------------------------------------------

    def extract(self, stream: str, state: Read | None) -> Iterator[Record]:
        self._canceled.clear()
        if isinstance(state, ChangeRead):
            yield from self._extract_cdc(stream, state)
        elif state and state.row_limit:
            yield from self._extract_capped(stream, state)
        else:
            yield from self._extract_query(stream, state)

    def _read_columns(self, database: str, table: str) -> list[_Column]:
        # Only the columns the pipeline copies (#210), and always by name: SELECT * leaves out a
        # column made INVISIBLE, which discover and the binary log both have.
        columns = self._describe(database, table)
        if self.copied_columns is not None:
            keep = set(self.copied_columns)
            columns = [c for c in columns if c.name in keep]
        if not columns:
            raise PipelineConfigError(f"{database}.{table} has none of the columns the pipeline copies")
        return columns

    def _let_go(self, conn, cur, finished: bool) -> None:
        # The driver's close of an unbuffered cursor first reads every row still to come: a read
        # that stops early ends its connection instead, and the server stops sending.
        if not finished:
            if cur._result is not None:
                cur._result.unbuffered_active = False
            cur.connection = None
            conn._force_close()
            return
        try:
            cur.close()
        except Exception:
            pass

    def _rows(self, stream: str, columns: list[_Column], query: str, params: list, operation) -> Iterator[Record]:
        import pymysql
        import pymysql.cursors

        # Unbuffered: the driver's default cursor reads the whole table into memory first.
        conn = self._conn
        cur = conn.cursor(pymysql.cursors.SSCursor)
        finished = False
        try:
            try:
                # Always formatted, with no values too: the names in it have their % doubled.
                cur.execute(query, params)
                while True:
                    rows = cur.fetchmany(_FETCH_SIZE)
                    if not rows:
                        finished = True
                        break
                    for row in rows:
                        yield Record(
                            stream=stream,
                            data={c.name: c.read(v) for c, v in zip(columns, row)},
                            extracted_at=datetime.now(timezone.utc),
                            operation=operation,
                        )
            except pymysql.err.MySQLError as exc:
                # The server's own refusal ends the rows: there are none left to read.
                finished = True
                unreadable = _unreadable(stream, exc)
                if unreadable is None:
                    raise
                raise unreadable from None
        finally:
            self._let_go(conn, cur, finished)

    # Reading by batches ---------------------------------------------------------------------------

    batch_text = "mysql"

    def hands_over(self, stream: str, columns: list[str]) -> bool:
        types = {c.name: c.data_type for c in self._describe(*self._locate(stream))}
        return all(types.get(c) in _TEXT_READ for c in columns)

    def carried_as_text(self, stream: str, columns: list[str]) -> set[str]:
        types = {c.name: c.data_type for c in self._describe(*self._locate(stream))}
        return {c for c in columns if types.get(c) in _STR_READ}

    def highest_cursor(self):
        return self._highest

    def _text_connection(self):
        # A second connection, whose driver hands each value over as the text the server sent
        # and converts none: only what a query binds is still written by the driver.
        import pymysql.converters

        if self._text_conn is None:
            binds = {k: v for k, v in pymysql.converters.conversions.items() if not isinstance(k, int)}
            conn = self._open(conv=binds)
            try:
                self._in_utc(conn)
            except BaseException:
                conn.close()
                raise
            self._text_thread_id = conn.thread_id()
            self._text_conn = conn
        return self._text_conn

    def extract_batches(self, stream: str, columns: list[str], read: IncrementalRead | None = None) -> Iterator[Batch]:
        self._canceled.clear()
        yield from self._text_batches(stream, columns, read)

    snapshot_by_batches = True

    def extract_snapshot(self, stream: str, columns: list[str], read: ChangeRead) -> Iterator[Batch | list[Record]]:
        # CDC with no place in the binary log: the place first, as _extract_cdc takes it, then
        # every row as a full read's batches, then the changes logged meanwhile, as records.
        self._canceled.clear()
        database, table = self._locate(stream)
        server, start = self._begin_cdc(read)
        if start is None:
            start = self._log_end()
            yield from self._kept_awake(self._text_batches(stream, columns, None))
        held: list[Record] = []
        for record in self._changes_since(stream, database, table, read, start, server):
            held.append(record)
            if len(held) >= _FETCH_SIZE:
                yield held
                held = []
        if held:
            yield held

    def _kept_awake(self, batches: Iterator[Batch]) -> Iterator[Batch]:
        # The first connection, which reads the log's end after these batches, waits while the
        # batch connection reads them: pinged between batches a third of the way to the idle
        # time the server closes a session after (wait_timeout), so a long snapshot keeps it.
        with self._conn.cursor() as cur:
            cur.execute("SELECT @@SESSION.wait_timeout")
            every = int(cur.fetchone()[0]) / 3
        last = time.monotonic()
        for batch in batches:
            if time.monotonic() - last >= every:
                self._conn.ping(reconnect=False)
                last = time.monotonic()
            yield batch

    def _text_batches(self, stream: str, columns: list[str], read: IncrementalRead | None) -> Iterator[Batch]:
        # The rows _extract_query gives for this read, by the same query, each value as the
        # server's own text of it, gathered into string columns as it arrives: bytes as their hex,
        # every other column as it is. An incremental read's highest cursor value is read from
        # the cursor column's text with the driver's own converter, as a record carries it.
        import pyarrow as pa
        import pymysql
        import pymysql.converters
        import pymysql.cursors

        self._highest = None
        database, table = self._locate(stream)
        described = {c.name: c for c in self._describe(database, table)}
        chosen = [described[c] for c in columns]
        select = ", ".join(
            f"HEX({_qf(c.name)})" if c.data_type in _HEXED else _selected(c.name, c.data_type) for c in chosen
        )
        query = f"SELECT {select} FROM {_qf(database)}.{_qf(table)}"
        params: list = []
        followed = None
        if read is not None:
            cursor = read.cursor_column
            followed = columns.index(cursor) if cursor in columns else None
            if read.cursor_value is not None:
                refused = _not_a_watermark(read.cursor_value, f"{database}.{table}'s {cursor}")
                mark = self._mark(list(described.values()), cursor, read.cursor_value, refused)
                operator = ">=" if read.inclusive else ">"
                query += f" WHERE ({_qf(cursor)} {operator} %s OR {_qf(cursor)} IS NULL)"
                params.append(mark)
        held: list = []
        size = 0
        conn = self._text_connection()
        cur = conn.cursor(pymysql.cursors.SSCursor)
        finished = False
        try:
            try:
                # A cancel that came while the connection was opening had no thread of it to end.
                if self._canceled.is_set():
                    raise RuntimeError("The read was canceled")
                cur.execute(query, params)
                convert = None
                if followed is not None:
                    convert = pymysql.converters.decoders.get(cur.description[followed][1])
                while True:
                    rows = cur.fetchmany(_TEXT_FETCH_SIZE)
                    finished = not rows
                    if rows:
                        by_column = list(zip(*rows))
                        held.append(pa.table([pa.array(values, pa.string()) for values in by_column], names=columns))
                        size += held[-1].nbytes
                        if followed is not None:
                            self._highest = _highest(self._highest, by_column[followed], chosen[followed], convert)
                    if held and (size >= _BATCH_BYTES or not rows):
                        gathered, held, size = pa.concat_tables(held), [], 0
                        yield Batch(
                            stream=stream, rows=gathered, extracted_at=datetime.now(timezone.utc), text=self.batch_text
                        )
                    if not rows:
                        break
            except pymysql.err.MySQLError as exc:
                finished = True
                unreadable = _unreadable(stream, exc)
                if unreadable is None:
                    raise
                raise unreadable from None
        finally:
            self._let_go(conn, cur, finished)

    def _select(self, database: str, table: str, columns: list[_Column]) -> str:
        return f"SELECT {', '.join(_selected(c.name, c.data_type) for c in columns)} FROM {_qf(database)}.{_qf(table)}"

    def _mark(self, described: list[_Column], column: str, value, refused: PipelineConfigError):
        found = next((c for c in described if c.name == column), None)
        if found is None or value is None:
            return value
        try:
            return found.mark(value)
        except ValueError:
            raise refused from None

    def _extract_query(self, stream: str, state: IncrementalRead | None) -> Iterator[Record]:
        database, table = self._locate(stream)
        columns = self._read_columns(database, table)
        query = self._select(database, table, columns)
        params: list = []
        if state and state.cursor_value is not None:
            cursor = state.cursor_column
            refused = _not_a_watermark(state.cursor_value, f"{database}.{table}'s {cursor}")
            mark = self._mark(self._describe(database, table), cursor, state.cursor_value, refused)
            # NULL never compares past a watermark; reading such rows again is harmless (writes
            # dedup on the key) and is the only way they are ever copied.
            operator = ">=" if state.inclusive else ">"
            query += f" WHERE ({_qf(cursor)} {operator} %s OR {_qf(cursor)} IS NULL)"
            params.append(mark)
        yield from self._rows(stream, columns, query, params, None)

    @classmethod
    def row_cap_problem(cls, read_options: dict) -> str | None:
        return None

    def resume_position(self) -> dict | None:
        return self._resume

    def _extract_capped(self, stream: str, state: IncrementalRead) -> Iterator[Record]:
        # At most row_limit rows, in (cursor, key) order with NULL cursors first, where MySQL's
        # indexes have them: strictly after where the last capped run stopped, else from the
        # watermark. The NULLs come first, in key order, then every cursor past the watermark.
        self._resume = None
        database, table = self._locate(stream)
        described = self._describe(database, table)
        columns = self._read_columns(database, table)
        cursor = state.cursor_column
        keys = [k for k in state.key_columns or [] if k != cursor]
        by_name = {d.name: d for d in described}

        def ordered(name: str) -> str:
            # An ENUM or SET sorts by its members' numbers and compares with a value by its text:
            # as text in both, or the read resumes somewhere its own order never reached.
            column = by_name.get(name)
            return f"CAST({_qf(name)} AS CHAR)" if column and column.data_type in ("enum", "set") else _qf(name)

        c = ordered(cursor)
        ordered_keys = [ordered(k) for k in keys]
        resume = state.resume
        watermark = state.cursor_value
        operator = ">=" if state.inclusive else ">"
        params: list = []
        where = None
        if resume is None:
            if watermark is not None:
                refused = _not_a_watermark(watermark, f"{database}.{table}'s {cursor}")
                where = f"({c} {operator} %s OR {c} IS NULL)"
                params.append(self._mark(described, cursor, watermark, refused))
        else:
            values = [resume["cursor"], *resume["key"]]
            refused = PipelineConfigError(
                f"Where the last capped run stopped ({', '.join(_kind(v) for v in values)}) isn't a value of "
                f"{database}.{table}'s {', '.join([cursor, *keys])}: restart the pipeline from the beginning"
            )
            key_marks = [self._mark(described, k, v, refused) for k, v in zip(keys, resume["key"])]

            def after(names: list[str], values: list) -> str:
                # Past these values, in the order of these columns: a step for each, since MySQL
                # finds no place in an index from a comparison of rows and walks it from its start.
                steps = []
                for i, name in enumerate(names):
                    steps.append("(" + " AND ".join([*(f"{n} = %s" for n in names[:i]), f"{name} > %s"]) + ")")
                    params.extend(values[: i + 1])
                return f"({' OR '.join(steps)})"

            if resume["cursor"] is None:
                among_nulls = f"({c} IS NULL AND {after(ordered_keys, key_marks)})" if keys else None
                if watermark is not None:
                    past = f"{c} {operator} %s"
                    past_params = [self._mark(described, cursor, watermark, refused)]
                else:
                    past, past_params = f"{c} IS NOT NULL", []
                where = f"({among_nulls} OR {past})" if among_nulls else past
                params.extend(past_params)
            else:
                mark = self._mark(described, cursor, resume["cursor"], refused)
                where = after([c, *ordered_keys], [mark, *key_marks])
        query = self._select(database, table, columns)
        if where is not None:
            query += f" WHERE {where}"
        query += f" ORDER BY {', '.join([c, *ordered_keys])} LIMIT %s"
        params.append(int(cast(int, state.row_limit)))
        count, last = 0, None
        for record in self._rows(stream, columns, query, params, None):
            count += 1
            last = record.data
            yield record
        self._resume = (
            {"cursor": last[cursor], "key": [last[k] for k in keys]}
            if last is not None and count >= cast(int, state.row_limit)
            else None
        )

    # The binary log ------------------------------------------------------------------------------

    def _log_end(self) -> tuple[str, int]:
        # Where the binary log ends now. MySQL 8.4 dropped the old statement's name; MariaDB and
        # older MySQL have only that one.
        import pymysql

        try:
            rows = self._query("SHOW BINARY LOG STATUS")
        except pymysql.err.ProgrammingError as exc:
            if exc.args[0] != _ER_PARSE_ERROR:
                raise
            rows = self._query("SHOW MASTER STATUS")
        if not rows:
            raise PipelineConfigError("The source server writes no binary log (log_bin is off), which CDC reads")
        return rows[0][0], int(rows[0][1])

    def _server(self) -> str:
        # Which server a position in the log belongs to: a replica promoted in its place has other
        # files under the same names. MariaDB has no server_uuid.
        if self._maria:
            [(server_id, host)] = self._query("SELECT @@server_id, @@hostname")
            return f"{server_id}@{host}"
        [(server_uuid,)] = self._query("SELECT @@server_uuid")
        return server_uuid

    def _replays_from(self, checkpoint: dict, server: str) -> tuple[str, int] | None:
        # The place the last run reached, when this server's log still holds it; else None, and the
        # table is read whole again.
        file, pos = checkpoint.get("file"), checkpoint.get("pos")
        if not isinstance(file, str) or not isinstance(pos, int) or checkpoint.get("server") != server:
            return None
        sizes = {row[0]: int(row[1]) for row in self._query("SHOW BINARY LOGS")}
        # A log reset starts the files again under the same names: a place past its file's end is
        # in a file that is gone.
        if file not in sizes or pos > sizes[file]:
            return None
        return file, pos

    def _begin_cdc(self, state: ChangeRead) -> tuple[str, tuple[str, int] | None]:
        # The server read, and the place its log is replayed from: None for every row first.
        self._position = None
        server = self._server()
        start = self._replays_from(state.checkpoint or {}, server)
        self._full_snapshot = start is None
        return server, start

    def _extract_cdc(self, stream: str, state: ChangeRead) -> Iterator[Record]:
        database, table = self._locate(stream)
        server, start = self._begin_cdc(state)
        if start is None:
            # The place is read before the rows: what changes while they are read is in the log
            # past it, and replaying a change the snapshot already holds is harmless on the key.
            start = self._log_end()
            columns = self._read_columns(database, table)
            # Tagged INSERT so apply_changes upserts the rows already there.
            yield from self._rows(stream, columns, self._select(database, table, columns), [], Operation.INSERT)
        yield from self._changes_since(stream, database, table, state, start, server)

    def _changes_since(
        self, stream: str, database: str, table: str, state: ChangeRead, start: tuple[str, int], server: str
    ) -> Iterator[Record]:
        # The table's changes from `start` to the log's end as it is now, then the place reached.
        import pymysql

        end = self._log_end()
        reached = start
        while _position(*end) > _position(*start):
            replaced = False
            try:
                server_id = self._server_id(state.slot)
                key = state.key_columns
                for record in self._changes(stream, database, table, start, end, key, server_id):
                    if isinstance(record, tuple):
                        reached = record
                    elif record is None:
                        replaced = True
                    else:
                        yield record
            except pymysql.err.OperationalError as exc:
                if exc.args and exc.args[0] == _ER_BINLOG_GONE and not self._full_snapshot:
                    # Purged between the check and the read: no checkpoint, so the next run reads
                    # the table whole. Retried, not a configuration error.
                    raise RuntimeError(
                        "The source server no longer has the binary log this pipeline was reading; "
                        "restart the pipeline from the beginning"
                    ) from None
                raise
            if not replaced or self._canceled.is_set():
                break
            # Other rows are in the table now, and the log has none of them: every row it had is
            # gone, and it is read whole again, from a place in the log taken first.
            start = reached = self._log_end()
            yield Record(stream, {}, datetime.now(timezone.utc), Operation.TRUNCATE)
            columns = self._read_columns(database, table)
            yield from self._rows(stream, columns, self._select(database, table, columns), [], Operation.INSERT)
            end = self._log_end()
        if self._canceled.is_set():
            raise RuntimeError("The read was canceled")
        self._position = {"file": reached[0], "pos": reached[1], "server": server}

    @staticmethod
    def _server_id(slot: str) -> int:
        # A replication client names itself with an id no other client of the server has: the
        # pipeline's own, in the upper half of the range, away from the ids servers are given.
        return 0x80000000 | (int(slot.rsplit("_", 1)[-1][:8], 16) & 0x7FFFFFFF)

    def _changes(
        self, stream, database, table, start, end, key, server_id
    ) -> Iterator[Record | tuple[str, int] | None]:
        # The table's row events from `start`, in order, until the log passes `end`; between them,
        # each place the read may resume from: the end of a whole transaction, as a (file, position).
        # None, and no more, where a statement put other rows in the table without logging them.
        from pymysqlreplication import BinLogStreamReader
        from pymysqlreplication.event import (
            ExecuteLoadQueryEvent,
            NotImplementedEvent,
            QueryEvent,
            RotateEvent,
            XAPrepareEvent,
            XidEvent,
        )
        from pymysqlreplication.row_event import (
            DeleteRowsEvent,
            PartialUpdateRowsEvent,
            UpdateRowsEvent,
            WriteRowsEvent,
        )

        described = {c.name: c for c in self._describe(database, table)}
        # A server may take names differing only in case for one table (lower_case_table_names): 1
        # logs them in lower case, and 2 as they were made, which the reader's own filter would miss.
        [(ignores_case,)] = self._query("SELECT @@lower_case_table_names")

        def folded(name: str) -> str:
            return name.lower() if ignores_case else name

        place = (folded(database), folded(table))

        def is_ours(schema: str, name: str) -> bool:
            return (folded(schema), folded(name)) == place

        reader = BinLogStreamReader(
            connection_settings={},
            server_id=server_id,
            blocking=False,
            resume_stream=True,
            log_file=start[0],
            log_pos=start[1],
            # Every event, the ones it can't decode too, and never its only_events: it matches a class
            # exactly and drops the rest without a word, a partial update and a logged LOAD DATA among
            # them. What this loop doesn't know, it passes over itself, and saves no place at.
            filter_non_implemented_events=False,
            only_schemas=None if ignores_case == 2 else [place[0]],
            only_tables=None if ignores_case == 2 else [place[1]],
            pymysql_wrapper=lambda **kwargs: self._open(**kwargs),
            # Never the reader's is_mariadb: under it the read starts from a GTID state and ignores the
            # file and position, replaying the log from its start on every run (measured on 11.4).
            # By file and position MariaDB's log reads as MySQL's does.
        )
        self._reader = reader
        deadline = time.monotonic() + _CDC_DRAIN_TIMEOUT
        target = _position(*end)
        # Inside a transaction, from its BEGIN or XA START to its end: no place is saved there, so a
        # run never stops, and the next never starts, with part of one read.
        open_transaction = in_xa = False
        names_table = re.compile(rf"(?<![\w$]){re.escape(table)}(?![\w$])", re.IGNORECASE)

        def as_statement() -> PipelineConfigError:
            # A session logging by statement, whatever the server's setting: the change is in the
            # log as its SQL, with no rows to read.
            return PipelineConfigError(
                f"The binary log holds a change to {stream} logged as a statement, not as rows "
                "(a session with binlog_format = STATEMENT), which CDC can't read. Restart the "
                "pipeline from the beginning"
            )

        try:
            for event in reader:
                if self._canceled.is_set():
                    raise RuntimeError("The read was canceled")
                at = (reader.log_file, reader.log_pos)
                if isinstance(event, NotImplementedEvent):
                    if event.event_type in _COMPRESSED_EVENTS:
                        # The reader skips these whole, rows and commit: read on, and the place
                        # would move past changes never delivered.
                        raise PipelineConfigError(
                            "The binary log holds compressed changes, which CDC can't read. Turn "
                            "binlog_transaction_compression (MySQL) or log_bin_compress (MariaDB) off on the "
                            "source server, for every session that sets it, then restart the pipeline from the "
                            "beginning"
                        )
                    continue
                if isinstance(event, (WriteRowsEvent, UpdateRowsEvent, DeleteRowsEvent)):
                    if is_ours(event.schema, event.table):
                        if in_xa:
                            # Logged when the transaction was prepared: whether it commits or rolls
                            # back comes later, and anywhere in the log.
                            raise PipelineConfigError(
                                f"{stream} was changed in an XA transaction, which CDC can't follow to its "
                                "commit or rollback. Restart the pipeline from the beginning"
                            )
                        if isinstance(event, PartialUpdateRowsEvent):
                            raise PipelineConfigError(
                                f"The binary log holds an update to {stream} with a JSON value logged in part "
                                "(binlog_row_value_options). Empty that setting on the source server, for every "
                                "session that sets it, then restart the pipeline from the beginning"
                            )
                        yield from self._row_records(stream, event, described, key)
                    continue
                if isinstance(event, ExecuteLoadQueryEvent):
                    if _loads_into(event, names_table):
                        raise as_statement()
                    continue
                if isinstance(event, QueryEvent):
                    query = event.query if isinstance(event.query, str) else event.query.decode("utf-8", "replace")
                    default = (
                        event.schema.decode("utf-8", "replace") if isinstance(event.schema, bytes) else event.schema
                    )
                    statement = _without_comments(query).strip()
                    words = statement.upper().rstrip(";").split(None, 2)
                    if words == ["BEGIN"]:
                        open_transaction = True
                        continue
                    if words[:1] == ["XA"]:
                        # XA START opens one, XA END closes its rows; its PREPARE, COMMIT and ROLLBACK
                        # come later, each by itself.
                        if words[1:2] == ["START"]:
                            open_transaction = in_xa = True
                            continue
                        open_transaction = in_xa = False
                    elif words[:1] and words[0] in _DML:
                        if names_table.search(_without_comments(query, strings=False)):
                            raise as_statement()
                    elif words[:1] and words[0] in ("COMMIT", "ROLLBACK") and len(words) == 1:
                        open_transaction = False
                    if any(
                        folded(name) == place[0] if schema is None else is_ours(schema, name)
                        for schema, name in _replaced(query, default or "")
                    ):
                        yield None
                        return
                    truncated = _truncated(query, default)
                    if truncated is not None and is_ours(*truncated):
                        yield Record(stream, {}, datetime.now(timezone.utc), Operation.TRUNCATE)
                elif isinstance(event, (XidEvent, XAPrepareEvent, RotateEvent)):
                    # A transaction never runs from one file into the next.
                    open_transaction = in_xa = False
                else:
                    continue
                if open_transaction:
                    continue
                # A commit (an Xid, or a statement that commits by itself) or a new file: every
                # transaction before here has been delivered whole.
                yield at
                # Out of time only once past where it began: the stream opens with its own file's name.
                if _position(*at) >= target or (time.monotonic() >= deadline and _position(*at) > _position(*start)):
                    break
        finally:
            self._reader = None
            reader.close()

    def _row_records(self, stream, event, described: dict, key) -> list[Record]:
        now = datetime.now(timezone.utc)

        table_map = getattr(event, "table_map", {}).get(getattr(event, "table_id", None))
        named = getattr(table_map, "column_name_flag", True)

        def values(logged: dict, absent: dict) -> dict:
            if not named or any(n.startswith("UNKNOWN_COL") and n not in described for n in logged):
                # Written while binlog_row_metadata was not FULL: the event names no columns.
                raise PipelineConfigError(
                    f"The binary log holds changes to {stream} written without binlog_row_metadata = FULL, "
                    "which name no columns. Set it on the source server, then restart the pipeline from "
                    "the beginning"
                )
            return {n: self._logged(stream, described.get(n), n, v, absent.get(n)) for n, v in logged.items()}

        records = []
        name = type(event).__name__
        for row in event.rows:
            if name == "DeleteRowsEvent":
                records.append(Record(stream, values(row["values"], row["none_sources"]), now, Operation.DELETE))
            elif name == "WriteRowsEvent":
                records.append(Record(stream, values(row["values"], row["none_sources"]), now, Operation.INSERT))
            else:
                old = values(row["before_values"], row["before_none_sources"])
                new = values(row["after_values"], row["after_none_sources"])
                # The row left its old key: without a DELETE for it, that key's row stays in the
                # final table. The key is the pipeline's, which every write dedups on.
                moved = key if key and set(key) <= old.keys() else list(old)
                if any(new.get(k) != old[k] for k in moved):
                    records.append(Record(stream, old, now, Operation.DELETE))
                records.append(Record(stream, new, now, Operation.UPDATE))
        return records

    @staticmethod
    def _logged(stream: str, column: _Column | None, name: str, value, absent: str | None):
        # The reader gives None for more than NULL, and says which (its NONE_SOURCE words).
        if value is not None:
            return column.logged(value) if column is not None else value
        if absent in (None, "null"):
            return None
        if absent == "empty set":
            return ""
        if absent == "cols bitmap":
            raise PipelineConfigError(
                f"The binary log holds changes to {stream} written without binlog_row_image = FULL, which "
                f"leave out {name}. Set it on the source server, then restart the pipeline from the beginning"
            )
        if absent == "same with before values":
            raise PipelineConfigError(
                f"The binary log holds a JSON update to {stream}'s {name} logged in part "
                "(binlog_row_value_options). Empty that setting on the source server, then restart the "
                "pipeline from the beginning"
            )
        raise PipelineConfigError(
            f"A change to {stream} has a date in {name} the binary log's reader can't read (a zero date, or "
            "one with a zero month or day). Read the table with FULL_LOAD or INCREMENTAL"
        )

    def cdc_prerequisite_problems(self, stream: str) -> list[str]:
        import pymysql

        problems = []
        settings = {
            name.lower(): value
            for name, value in self._query(
                "SHOW GLOBAL VARIABLES WHERE Variable_name IN "
                "('log_bin', 'binlog_format', 'binlog_row_image', 'binlog_row_metadata', 'binlog_row_value_options', "
                "'binlog_transaction_compression', 'log_bin_compress')"
            )
        }
        if (settings.get("log_bin") or "").upper() != "ON":
            problems.append(
                "the binary log is off on the source (log_bin); CDC reads it (turn it on and restart the server)"
            )
        if (settings.get("binlog_format") or "").upper() != "ROW":
            problems.append(
                f"binlog_format is {settings.get('binlog_format')!r} on the source; CDC needs 'ROW' "
                "(SET GLOBAL binlog_format = 'ROW')"
            )
        if (settings.get("binlog_row_image") or "").upper() != "FULL":
            problems.append(
                f"binlog_row_image is {settings.get('binlog_row_image')!r} on the source; CDC needs 'FULL' "
                "(SET GLOBAL binlog_row_image = 'FULL')"
            )
        if "binlog_row_metadata" not in settings:
            problems.append(
                "the source server has no binlog_row_metadata setting; CDC needs MySQL 8.0.14 or MariaDB 10.5 and later"
            )
        elif settings["binlog_row_metadata"].upper() != "FULL":
            problems.append(
                f"binlog_row_metadata is {settings['binlog_row_metadata']!r} on the source; CDC needs 'FULL' "
                "(SET GLOBAL binlog_row_metadata = 'FULL')"
            )
        if settings.get("binlog_row_value_options"):
            problems.append(
                "binlog_row_value_options is set on the source, which logs a JSON update in part; CDC needs it "
                "empty (SET GLOBAL binlog_row_value_options = '')"
            )
        for name in ("binlog_transaction_compression", "log_bin_compress"):
            if (settings.get(name) or "").upper() == "ON":
                problems.append(
                    f"{name} is on on the source, and CDC can't read a compressed binary log (SET GLOBAL {name} = OFF)"
                )
        if settings.get("log_bin", "").upper() == "ON":
            try:
                self._log_end()
                self._query("SHOW BINARY LOGS")
            except pymysql.err.MySQLError as exc:
                if not exc.args or exc.args[0] not in _ER_ACCESS:
                    raise
                problems.append(
                    "the source user may not read the binary log's position; grant it REPLICATION CLIENT "
                    "(GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO the user)"
                )
        grants = " ".join(row[0] for row in self._query("SHOW GRANTS")).upper()
        # A role's privileges aren't listed with the user's own: with a role granted, not judged.
        has_role = re.search(r"GRANT `[^`]+`@`[^`]+` TO", grants) is not None
        if not has_role and not re.search(r"(REPLICATION SLAVE|ALL PRIVILEGES)[^;]*? ON \*\.\*", grants):
            problems.append(
                "the source user needs REPLICATION SLAVE for CDC (GRANT REPLICATION SLAVE, REPLICATION CLIENT "
                "ON *.* TO the user)"
            )
        database, table = self._locate(stream)
        if self._is_table(database, table) is False:
            problems.append(f"{stream} is a view; CDC reads a table's changes")
        cascades = self._query(
            "SELECT constraint_name FROM information_schema.referential_constraints "
            "WHERE constraint_schema = %s AND table_name = %s "
            "AND (delete_rule IN ('CASCADE', 'SET NULL') OR update_rule IN ('CASCADE', 'SET NULL')) "
            "ORDER BY constraint_name",
            (database, table),
        )
        if cascades and not self._logs_cascades():
            names = ", ".join(name for (name,) in cascades)
            problems.append(
                f"{stream}'s foreign key {names} changes its rows by itself (ON DELETE or ON UPDATE with CASCADE or "
                "SET NULL), and the server writes no such change to the binary log. Read the table with FULL_LOAD, "
                "make the key RESTRICT, or use MySQL 9.6 or later, which logs them"
            )
        return problems

    def _logs_cascades(self) -> bool:
        # MySQL 9.6 carries a foreign key's cascade out where it is logged, unless told to leave it
        # to InnoDB as before (innodb_native_foreign_keys). An older server and MariaDB lack the setting.
        rows = self._query("SHOW GLOBAL VARIABLES LIKE 'innodb_native_foreign_keys'")
        return bool(rows) and rows[0][1].upper() == "OFF"

    def extracted_full_snapshot(self) -> bool:
        return self._full_snapshot

    def checkpoint(self) -> dict | None:
        return self._position

    def cancel(self) -> None:
        # MySQL ends a statement only from another connection: KILL QUERY names the read's own, and
        # the waiting statement then fails there. A read of the binary log stops at its next event,
        # and its socket is shut so a read waiting on the server returns.
        self._canceled.set()
        reader = self._reader
        if reader is not None:
            try:
                reader._stream_connection._sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
        if self._conn is None or self._thread_id is None:
            return
        killer = self._open()
        try:
            with killer.cursor() as cur:
                # The batch read's connection first: while it reads, the first sits idle, and one
                # the server has since closed (wait_timeout) is no thread to end, which fails.
                if self._text_thread_id is not None:
                    cur.execute(f"KILL QUERY {int(self._text_thread_id)}")
                cur.execute(f"KILL QUERY {int(self._thread_id)}")
        finally:
            killer.close()

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self._text_conn is not None:
            try:
                self._text_conn.close()
            except Exception:
                pass
            self._text_conn = None
            self._text_thread_id = None


def _highest(highest, texts, column: _Column, convert):
    # The highest of a read's cursor values so far, each as a record carries it: the driver's own
    # converter over the server's text, then the column's reading of that, bytes from their hex.
    # Never a value that can't be a watermark (a zero date, a TIME outside one day: a ServerText).
    for text in texts:
        if text is None:
            continue
        if column.data_type in _HEXED:
            value = bytes.fromhex(text)
        else:
            value = column.read(convert(text) if convert is not None else text)
        if not isinstance(value, ServerText) and (highest is None or value > highest):
            highest = value
    return highest


def _unreadable(stream: str, exc) -> PipelineConfigError | None:
    # The source's own query failed on a value it holds (a view's conversion): MySQL's message can
    # quote it. The error's number and where, never the value; no retry changes it.
    import pymysql

    code = exc.args[0] if exc.args else None
    if not isinstance(exc, pymysql.err.DataError) and code not in _VALUE_ERRORS:
        return None
    return PipelineConfigError(
        f"Reading {stream} failed on a value it holds (MySQL error {code}). Correct the row, or the view's "
        "definition, at the source"
    )


def _not_a_watermark(value, place: str) -> PipelineConfigError:
    # The value's kind, never the value: the message goes out in alerts.
    return PipelineConfigError(f"The watermark, {_kind(value)}, isn't a value of {place}")
