import struct
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, cast

from ferryman import cloud
from ferryman.connectors.base import FAILED, NOT_CHECKED, PASSED, WARNING, AccessCheck
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS
from ferryman.errors import PipelineConfigError

# Connecting to SQL Server / Azure SQL, shared by the source and the destination.

_DEFAULT_DRIVER = "ODBC Driver 18 for SQL Server"
# unixODBC treats DRIVER={/some/path} as a shared library to load, so a free-text driver let
# any user make the API process load any file on the host. Microsoft's drivers only.
_ALLOWED_DRIVERS = (_DEFAULT_DRIVER, "ODBC Driver 17 for SQL Server")


def connection_schema(*, database_example: str, schema_description: str, reading: dict | None = None) -> dict:
    # The settings of a SQL Server connection, which its source and its destination share: they
    # differ in their wording, and in `reading`, the settings only a read takes.
    return {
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
                "examples": [database_example],
            },
            "schema": {
                "type": "string",
                "title": "Schema",
                "examples": ["dbo"],
                "x-pair": True,
                "description": schema_description,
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
            **(reading or {}),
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
        # A misspelled key was silently ignored, falling back to the default.
        "additionalProperties": False,
    }


def _qi(ident: str) -> str:
    # T-SQL bracket-quote: escape a literal ] as ]].
    return "[" + ident.replace("]", "]]") + "]"


def _braced(value) -> str:
    # ODBC brace quoting: inside {...} a ';' or '=' is data, and '}' is written '}}'.
    # Unbraced, a password like "p;TrustServerCertificate=yes" became connection keywords.
    return "{" + str(value).replace("}", "}}") + "}"


# msodbcsql.h's SQL_COPT_SS_ACCESS_TOKEN (SQL_COPT_SS_BASE + 56): a Microsoft Entra token to sign
# in with, set before connecting.
_SQL_COPT_SS_ACCESS_TOKEN = 1256


def _access_token(token: str) -> bytes:
    # The driver's ACCESSTOKEN: a 4-byte length, then the token as UTF-16-LE, no terminator.
    data = token.encode("utf-16-le")
    return struct.pack(f"<I{len(data)}s", len(data), data)


def _build_connection_string(config: dict, *, by_token: bool = False, driver: bool = True) -> str:
    # Checked here as well as in config_schema: /test connects a stored config without
    # re-validating it.
    chosen = config.get("odbc_driver", _DEFAULT_DRIVER)
    if chosen not in _ALLOWED_DRIVERS:
        raise PipelineConfigError(f"odbc_driver must be one of {list(_ALLOWED_DRIVERS)}, not {chosen!r}")
    flags = {}
    for key, default in (("encrypt", "yes"), ("trust_server_certificate", "no")):
        value = config.get(key, default)
        if value not in ("yes", "no"):
            raise PipelineConfigError(f"{key} must be 'yes' or 'no', not {value!r}")
        flags[key] = value
    server = f"{config['server']},{config.get('port', 1433)}"
    parts = [
        *([f"DRIVER={{{chosen}}}"] if driver else []),
        f"SERVER={_braced(server)}",
        f"DATABASE={_braced(config['database'])}",
    ]
    # Signing in with a token, the driver refuses UID and PWD alongside it.
    if not by_token:
        parts += [f"UID={_braced(config['user'])}", f"PWD={_braced(config.get('password', ''))}"]
    parts += [
        f"Encrypt={flags['encrypt']}",
        f"TrustServerCertificate={flags['trust_server_certificate']}",
    ]
    return ";".join(parts) + ";"


_SQL_SS_TIMESTAMPOFFSET = -155


def _datetimeoffset(raw: bytes) -> datetime:
    # pyodbc has no decoder for datetimeoffset (ODBC type -155) and fails the whole fetch;
    # the driver hands over SQL_SS_TIMESTAMPOFFSET_STRUCT: year, month, day, hour, minute,
    # second (shorts), fraction in nanoseconds (uint), timezone hour/minute (shorts).
    year, month, day, hour, minute, second, nanos, tz_h, tz_m = struct.unpack("<6hI2h", raw)
    tz = timezone(timedelta(hours=tz_h, minutes=tz_m))
    return datetime(year, month, day, hour, minute, second, nanos // 1000, tz)


class GuardedCursor:
    # pyodbc's cursor, whose close and cancel never overlap. cancel() comes from the heartbeat's
    # thread while the run's waits in a statement: SQLCancel wakes it, and its close freed the
    # statement handle while SQLCancel was still using it, which crashed the process (SIGSEGV in
    # CI, #442). The lock is the connector's, which close() takes too.
    __slots__ = ("_cursor", "_lock", "_closed")

    def __init__(self, cursor, lock) -> None:
        object.__setattr__(self, "_cursor", cursor)
        object.__setattr__(self, "_lock", lock)
        object.__setattr__(self, "_closed", False)

    def __getattr__(self, name):
        return getattr(self._cursor, name)

    def __setattr__(self, name, value) -> None:
        setattr(self._cursor, name, value)

    def close(self) -> None:
        with self._lock:
            object.__setattr__(self, "_closed", True)
            self._cursor.close()

    def cancel(self) -> None:
        with self._lock:
            if not self._closed:  # closed already: nothing runs on it to stop
                self._cursor.cancel()


def open_connection(config: dict, cloud_token: str | None):
    import pyodbc  # lazy: the native driver lives in the worker image, not every host

    # Off before the process's first connection, which is where it takes effect: unixODBC's
    # pool doesn't tell access tokens apart, so a pooled connection signed in as one identity
    # could be handed to a connect with another's token.
    pyodbc.pooling = False
    by_token = cloud_token is not None
    token = {"attrs_before": {_SQL_COPT_SS_ACCESS_TOKEN: _access_token(cast(str, cloud_token))}} if by_token else {}
    conn = pyodbc.connect(_build_connection_string(config, by_token=by_token), timeout=CONNECT_TIMEOUT_SECONDS, **token)
    conn.add_output_converter(_SQL_SS_TIMESTAMPOFFSET, _datetimeoffset)
    return conn


# A token is replaced this long before it expires, or this long after it was made when its
# expiry can't be read: as Blob Storage's.
_RENEW_BEFORE = timedelta(minutes=5)
_RENEW_UNREADABLE_AFTER = timedelta(minutes=45)


class _AccessToken:
    __slots__ = ("token", "expires_on")

    def __init__(self, token: str, expires_on: int | None) -> None:
        self.token = token
        self.expires_on = expires_on


class _Token:
    # mssql-python's token_provider. A bulk copy signs in again each time it is called, so a
    # run longer than a token lasts needs a new one: made by cloud.py (renew), never by the
    # driver's own sign-in, and whatever scope the driver names.
    def __init__(self, token: str, renew: Callable[[], str] | None) -> None:
        self._token = token
        self._renew = renew
        self._renew_at = self._next_renewal()

    def _next_renewal(self) -> datetime:
        expires = cloud.token_expiry(self._token)
        return expires - _RENEW_BEFORE if expires else datetime.now(timezone.utc) + _RENEW_UNREADABLE_AFTER

    def get_token(self, scope: str) -> _AccessToken:
        if self._renew is not None and datetime.now(timezone.utc) >= self._renew_at:
            self._token = self._renew()
            self._renew_at = self._next_renewal()
        expires = cloud.token_expiry(self._token)
        return _AccessToken(self._token, int(expires.timestamp()) if expires else None)


def open_bulk_connection(config: dict, cloud_token: str | None, renew: Callable[[], str] | None) -> Any:
    # Microsoft's mssql-python, for the one thing pyodbc can't do: a TDS bulk copy
    # (cursor.bulkcopy_arrow), which the driver sends on a connection of its own, signed in as
    # this one is. It carries its own ODBC driver, so `odbc_driver` names nothing here.
    import mssql_python  # lazy, as pyodbc

    # As pyodbc's pool: off, so no connection signed in with one token serves another.
    mssql_python.pooling(enabled=False)
    by_token = cloud_token is not None
    return mssql_python.connect(
        _build_connection_string(config, by_token=by_token, driver=False),
        timeout=CONNECT_TIMEOUT_SECONDS,
        token_provider=_Token(cast(str, cloud_token), renew) if by_token else None,
    )


def schema_access(cursor, schema: str | None, *, create: bool) -> list[AccessCheck]:
    # What the connected user may do in the connection's schema (#288), from HAS_PERMS_BY_NAME and
    # the catalog: reading its tables (a source) or creating tables in it (a destination, `create`).
    # Asks only. SQL Server shows a user only the objects it holds some right on, so a schema it may
    # read nothing in looks empty to it.
    if not schema:
        return [
            AccessCheck(
                "May use its schema",
                NOT_CHECKED,
                "No schema is set: what it may do in one is checked when a pipeline names it.",
            )
        ]
    name = _qi(schema)
    cursor.execute(
        "SELECT USER_NAME(), SCHEMA_ID(?), HAS_PERMS_BY_NAME(?, 'SCHEMA', 'SELECT'), "
        "HAS_PERMS_BY_NAME(?, 'SCHEMA', 'ALTER'), HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CREATE TABLE'), "
        "(SELECT COUNT(*) FROM sys.objects WHERE schema_id = SCHEMA_ID(?) AND type IN ('U', 'V')), "
        # Seeing a table is not reading it: any right on it shows it. Asked of each one.
        # Or of any of its columns: a pipeline copies the columns it is granted.
        "(SELECT COUNT(*) FROM sys.objects o WHERE o.schema_id = SCHEMA_ID(?) AND o.type IN ('U', 'V') AND ("
        "HAS_PERMS_BY_NAME(QUOTENAME(SCHEMA_NAME(o.schema_id)) + '.' + QUOTENAME(o.name), 'OBJECT', 'SELECT') = 1 "
        "OR EXISTS (SELECT 1 FROM sys.columns c WHERE c.object_id = o.object_id AND HAS_PERMS_BY_NAME("
        "QUOTENAME(SCHEMA_NAME(o.schema_id)) + '.' + QUOTENAME(o.name), 'OBJECT', 'SELECT', c.name, 'COLUMN') = 1))), "
        "HAS_PERMS_BY_NAME(?, 'SCHEMA', 'INSERT'), HAS_PERMS_BY_NAME(?, 'SCHEMA', 'UPDATE'), "
        "HAS_PERMS_BY_NAME(?, 'SCHEMA', 'DELETE')",
        schema,
        name,
        name,
        schema,
        schema,
        name,
        name,
        name,
    )
    (user, schema_id, may_read, may_alter, may_create, visible, readable, may_insert, may_update, may_delete) = (
        cursor.fetchone()
    )
    who = _qi(user)
    if create:
        check = f"May create tables in schema {schema}"
        if schema_id is None:
            return [AccessCheck(check, FAILED, f"Schema {schema} does not exist in this database.")]
        if may_create and may_alter:
            # A table made in a schema belongs to the schema's owner, not to who made it: the
            # rights to fill and merge it are asked for themselves.
            data = f"May read and write tables in schema {schema}"

            def lacking(rights: dict) -> str:
                return ", ".join(right for right, has in rights.items() if not has)

            # Every write reads and inserts. UPDATE is MERGE's, a soft delete's and, in any mode, a
            # rebuilt column's refill; DELETE a hard delete's (AzureSqlDestination.merge_to_final,
            # _refill and apply_changes): a pipeline that appends and ignores deletes issues neither
            # until a column is rebuilt, and the connection can't know which
            # its pipelines will be. Missing, they are a warning, never a refusal: 0.35.0 refused
            # a user whose pipelines ran.
            missing = lacking({"SELECT": may_read, "INSERT": may_insert})
            if missing:
                return [
                    AccessCheck(check, PASSED),
                    AccessCheck(
                        data,
                        FAILED,
                        f"{user} has no {missing} on schema {schema}.",
                        f"GRANT {missing} ON SCHEMA::{name} TO {who};",
                    ),
                ]
            checks = [AccessCheck(check, PASSED), AccessCheck(data, PASSED)]
            some = lacking({"UPDATE": may_update, "DELETE": may_delete})
            if some:
                needs = {
                    "UPDATE, DELETE": "A pipeline that merges or soft-deletes needs UPDATE, as does any "
                    "pipeline when a column is rebuilt for a changed type; one that hard-deletes needs DELETE. "
                    "One that only appends and ignores deletes needs neither until a column is rebuilt.",
                    "UPDATE": "A pipeline that merges or soft-deletes needs UPDATE, as does any pipeline "
                    "when a column is rebuilt for a changed type; one that only appends and ignores deletes "
                    "does not until then.",
                    "DELETE": "A pipeline that hard-deletes needs DELETE; "
                    "one that only appends and ignores deletes does not.",
                }[some]
                checks.append(
                    AccessCheck(
                        f"May update and delete rows in schema {schema}",
                        WARNING,
                        f"{user} has no {some} on schema {schema}. {needs}",
                        f"GRANT {some} ON SCHEMA::{name} TO {who};",
                    )
                )
            return checks
        table, alter = f"GRANT CREATE TABLE TO {who};", f"GRANT ALTER ON SCHEMA::{name} TO {who};"
        if not may_create and not may_alter:
            detail, fix = (
                f"{user} has neither CREATE TABLE in the database nor ALTER on schema {schema}.",
                f"{table} {alter}",
            )
        elif not may_create:
            detail, fix = f"{user} has no CREATE TABLE in the database.", table
        else:
            detail, fix = f"{user} has no ALTER on schema {schema}.", alter
        return [AccessCheck(check, FAILED, detail, fix)]
    check = f"May read the tables in schema {schema}"
    grant = f"GRANT SELECT ON SCHEMA::{name} TO {who};"
    # Each table it sees is asked: a DENY on a table outweighs a GRANT on its schema. The schema's
    # own right decides only where there is no table to ask about.
    if may_read and readable == visible:
        return [AccessCheck(check, PASSED)]
    if readable:
        tables = "1 table" if readable == 1 else f"{readable:,} tables"
        return [AccessCheck(check, PASSED, f"{user} may read {tables} in schema {schema}.")]
    if visible:
        tables = "the 1 table" if visible == 1 else f"any of the {visible:,} tables"
        return [AccessCheck(check, FAILED, f"{user} may not read {tables} it sees in schema {schema}.", grant)]
    if schema_id is None:
        return [AccessCheck(check, FAILED, f"Schema {schema} does not exist in this database.")]
    return [
        AccessCheck(check, FAILED, f"{user} sees no table in schema {schema}: it holds no right to read there.", grant)
    ]
