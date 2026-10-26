import hashlib
import itertools
import json
import logging
import re
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Iterator

import psycopg2
from psycopg2 import errors, sql

from dataroute import cloud
from dataroute.connectors.base import BaseDestination, JsonText, SourceSchema, WriteResult
from dataroute.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, check_endpoint
from dataroute.connectors.pg_schemas import MAX_IDENTIFIER_BYTES, create_schema, list_schemas
from dataroute.enums import DeleteStrategy, WriteMode
from dataroute.errors import PipelineConfigError
from dataroute.records import Record

log = logging.getLogger(__name__)

_STAGING_META = ("_dr_extracted_at",)
_STAGING_PREFIX = "_dr_staging_"
# Curated metadata column propagated into the final table (the extraction timestamp,
# sourced from staging's _dr_extracted_at). Exposed to downstream consumers, so it does
# NOT use the _dr_ prefix — which is why a source column of this name is rejected.
_CURATED_TS = "_extracted_at"

# Curated soft-delete marker. NULL means the row is live; a timestamp is when DataRoute
# observed it missing from a snapshot. Like _extracted_at it is exposed to downstream
# consumers, so it is not _dr_-prefixed and a source column of this name is rejected.
_CURATED_DELETED = "_deleted_at"

_BUILTIN_BASE = {
    "smallint", "integer", "bigint", "numeric", "decimal", "real", "double precision",
    "boolean", "text", "character varying", "character", "bpchar", "date",
    "time", "time with time zone", "time without time zone",
    "timestamp", "timestamp with time zone", "timestamp without time zone",
    "uuid", "json", "jsonb", "bytea", "inet", "cidr", "macaddr", "interval",
}


def _staging_lock_key(schema: str, staging_table: str) -> int:
    digest = hashlib.blake2b(f"{schema}.{staging_table}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def _base_type(type_str: str) -> str:
    base = type_str.strip()
    if base.endswith("[]"):
        base = base[:-2].strip()
    paren = base.find("(")
    if paren != -1:
        base = base[:paren]
    return base.strip().lower()


def _unique_index_name(table: str) -> str:
    # Postgres cuts identifiers to 63 bytes: for a long table `<table>_dr_uk` became the
    # table's own name (or another table's), so it is shortened with a hash of the table.
    name = f"{table}_dr_uk"
    if len(name.encode()) <= 63:
        return name
    suffix = f"_{hashlib.blake2b(table.encode(), digest_size=4).hexdigest()}_dr_uk"
    head = table.encode()[: 63 - len(suffix.encode())].decode(errors="ignore")
    return head + suffix


def _ddl_type(type_str: str) -> str:
    # Built-in types (and arrays of them) are emitted verbatim, preserving
    # length/precision. Anything else (enum/domain/composite/custom) is stored as text.
    return type_str if _base_type(type_str) in _BUILTIN_BASE else "text"


def _params(type_str: str):
    m = re.search(r"\(([^)]*)\)", type_str)
    if not m:
        return ()
    return tuple(int(x) for x in m.group(1).split(","))


_FRACTIONAL_SECOND_TYPES = frozenset({
    "timestamp without time zone", "timestamp with time zone",
    "time without time zone", "time with time zone",
})


def _without_precision(type_str: str) -> str:
    return re.sub(r"\(\d+\)", "", type_str).strip().lower()


_INT_DIGITS = {"smallint": 5, "integer": 10, "bigint": 19}


def _widening_alter_keeps_values(current: str, target: str) -> bool:
    # A widening that is safe to leave alone isn't always safe to ALTER: converting into
    # character(n) space-pads every existing value, so only a char source may become one.
    padded = ("character", "bpchar")
    return not (_base_type(target) in padded and _base_type(current) not in padded)


def _is_widening(current: str, target: str) -> bool:
    # Array type changes aren't auto-widened (no implicit element cast); an unchanged
    # array type is already handled by the equality check before this is called.
    if current.strip().endswith("[]") or target.strip().endswith("[]"):
        return False
    cb, tb = _base_type(current), _base_type(target)
    char = ("character", "bpchar", "character varying")
    if tb == "text" and cb in char:
        return True
    if cb in char and tb in char:
        cl = (_params(current) or [None])[0]
        tl = (_params(target) or [None])[0]
        if tl is None:
            return True
        if cl is None:
            return False
        return tl >= cl
    int_rank = {"smallint": 1, "integer": 2, "bigint": 3}
    if cb in int_rank and tb in int_rank:
        return int_rank[tb] > int_rank[cb]
    if cb in int_rank and tb in ("numeric", "decimal"):
        # numeric(p,s) holds p-s integer digits; a bounded target must hold the integer
        # type's full range (bigint into numeric(10,2) overflowed on values past 99,999,999).
        tp = _params(target)
        if not tp:
            return True
        return (tp[0] - (tp[1] if len(tp) > 1 else 0)) >= _INT_DIGITS[cb]
    if cb in ("numeric", "decimal") and tb in ("numeric", "decimal"):
        cp, tp = _params(current), _params(target)
        if not tp:
            return True  # unbounded target holds anything
        if not cp:
            return False  # bounded target can't be guaranteed to hold an unbounded source
        cp_s = cp[1] if len(cp) > 1 else 0
        tp_s = tp[1] if len(tp) > 1 else 0
        # Safe iff neither integer-digit capacity (p - s) nor scale shrinks.
        return (tp[0] - tp_s) >= (cp[0] - cp_s) and tp_s >= cp_s
    if cb == "real" and tb == "double precision":
        return True
    # timestamp(p)/time(p), with or without time zone: _base_type cuts these at the "(",
    # so compare the type with the precision removed. No precision means 6.
    cf, tf = _without_precision(current), _without_precision(target)
    if cf == tf and cf in _FRACTIONAL_SECOND_TYPES:
        return ((_params(target) or (6,))[0]) >= ((_params(current) or (6,))[0])
    return False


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
    return (
        s.replace("\x00", "")
        .replace("\\", "\\\\")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _array_element_text(el) -> str:
    if isinstance(el, (bytes, memoryview)):
        return "\\x" + bytes(el).hex()
    if isinstance(el, (datetime, date, time)):
        return el.isoformat()
    return str(el)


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
        return _escape(json.dumps(_without_nul(value), default=str))
    if kind == "array" and isinstance(value, (list, tuple)):
        return _escape(_array_literal(value))
    if isinstance(value, (datetime, date, time)):
        return _escape(value.isoformat())
    if isinstance(value, uuid.UUID):
        return _escape(str(value))
    if isinstance(value, (dict, list)):
        return _escape(json.dumps(_without_nul(value), default=str))
    return _escape(str(value))


class PostgresDestination(BaseDestination):
    name = "postgres"
    display_name = "PostgreSQL"
    version = "1.0.0"
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [
        DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE
    ]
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
    config_schema = {
        "type": "object",
        "properties": {
            "host": {
                "type": "string",
                "title": "Host",
                "examples": ["db.internal"],
                "description": "Database server hostname or IP address.",
            },
            "port": {
                "type": "integer",
                "title": "Port",
                "minimum": 1,
                "maximum": 65535,
                "examples": [5432],
                "x-pair": True,
                "description": "Server port. Defaults to 5432.",
            },
            "dbname": {
                "type": "string",
                "title": "Database",
                "examples": ["app"],
                "description": "Name of the database to write to.",
            },
            "schema": {
                "type": "string",
                "title": "Schema",
                "examples": ["public"],
                "x-pair": True,
                "description": "Schema to write tables into. Defaults to public.",
            },
            "sslmode": {
                "type": "string",
                "title": "SSL mode",
                "enum": ["disable", "allow", "prefer", "require", "verify-ca", "verify-full"],
                "description": "libpq SSL mode. Defaults to the server's preference.",
            },
            "user": {
                "type": "string",
                "title": "User",
                "x-group": "credentials",
                "description": "Username for authentication.",
            },
            "password": {
                "type": "string",
                "title": "Password",
                "x-secret": True,
                "description": "Password for the user. Stored encrypted; never returned.",
            },
        },
        "required": ["host", "dbname", "user"],
        # A misspelled key (ssl_mode) was silently ignored, dropping the TLS requirement.
        "additionalProperties": False,
    }

    def __init__(self) -> None:
        self._conn = None
        self._schema = "public"

    def connect(self, config: dict) -> None:
        self._open(config, namespaces_only=False)

    def connect_for_namespaces(self, config: dict) -> None:
        # Listing and creating schemas cannot write into DataRoute's own tables, so the schema
        # they would default to is not refused here: choosing another one starts with this. The
        # instance has no schema, so every write method fails closed.
        self._open(config, namespaces_only=True)

    def _open(self, config: dict, namespaces_only: bool) -> None:
        endpoint = check_endpoint(config["host"], config.get("port", 5432), destination=True)
        self._schema = None if namespaces_only else config.get("schema", "public")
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
        )
        if endpoint.control_plane and not namespaces_only:
            self._refuse_dataroutes_own_schema()

    def _refuse_dataroutes_own_schema(self) -> None:
        # Allowed onto the control-plane server, a destination must still not write where
        # DataRoute's tables live (wherever alembic_version is): schema public + stream
        # "users" under REPLACE would truncate DataRoute's users, MERGE would overwrite
        # secrets or pipeline_runs.
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT to_regclass(format('%%I.alembic_version', %s::text))", (self._schema,)
            )
            (owned,) = cur.fetchone()
        self._conn.rollback()
        if owned is not None:
            self._conn.close()
            raise PipelineConfigError(
                f"schema {self._schema!r} holds DataRoute's own tables; a destination on the "
                f"control-plane database must use another schema"
            )

    def list_namespaces(self) -> list[str]:
        return list_schemas(self._conn)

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
            raise PipelineConfigError(
                "This connection is for namespace operations only; connect normally to write"
            )

    def _staging_ident(self, staging_table: str):
        self._require_schema()
        return sql.Identifier(self._schema, staging_table)

    def _business_defs(self, schema: SourceSchema, not_null=frozenset()):
        defs = []
        for name, dtype in schema.columns.items():
            nn = sql.SQL(" NOT NULL") if name in not_null else sql.SQL("")
            defs.append(
                sql.SQL("{} {}{}").format(sql.Identifier(name), sql.SQL(_ddl_type(dtype)), nn)
            )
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
        cur.execute(
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod) "
            "FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s AND a.attnum > 0 AND NOT a.attisdropped "
            "ORDER BY a.attnum",
            (schema, table),
        )
        return {name: dtype for name, dtype in cur.fetchall()}

    def _has_unique_on(self, cur, schema: str, table: str, pk_cols: list[str]) -> bool:
        # Only an index ON CONFLICT (pk) can infer: unique, valid, not partial, no
        # expressions. Comparing key columns only (the first indnkeyatts), so INCLUDE columns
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
            "AND i.indisvalid AND i.indisready AND i.indpred IS NULL AND i.indexprs IS NULL "
            "GROUP BY i.indexrelid",
            (schema, table),
        )
        target = sorted(pk_cols)
        return any(sorted(cols) == target for (cols,) in cur.fetchall())

    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
    ) -> None:
        # A column is data only if it does not start with `_dr_`, so such a source column
        # would be created but never populated or merged (or collide with a staging column).
        for column in current_schema.columns:
            if column.startswith("_dr_"):
                raise PipelineConfigError(
                    f"source has a column named {column}; the _dr_ prefix is reserved for "
                    f"DataRoute's staging columns"
                )
        for curated in (_CURATED_TS, _CURATED_DELETED):
            if curated in current_schema.columns:
                raise PipelineConfigError(
                    f"source has a column named {curated}, which collides with a curated "
                    f"column DataRoute writes to the final table"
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
                raise RuntimeError(
                    f"{self._schema}.{staging_table} is held by another run of this pipeline"
                )
            cur.execute(
                sql.SQL("DROP TABLE IF EXISTS {}").format(self._staging_ident(staging_table))
            )
            cur.execute(
                sql.SQL("CREATE TABLE {} ({})").format(
                    self._staging_ident(staging_table), sql.SQL(", ").join(staging_defs)
                )
            )

            existing = self._final_columns(cur, final_schema, final_table)
            if not existing:
                final_defs = self._business_defs(current_schema, current_schema.not_null) + [
                    sql.SQL("{} timestamptz NOT NULL DEFAULT now()").format(
                        sql.Identifier(_CURATED_TS)
                    ),
                    # Neither NOT NULL nor defaulted: NULL is what marks a row as live.
                    sql.SQL("{} timestamptz").format(sql.Identifier(_CURATED_DELETED)),
                ]
                pk_clause = (
                    sql.SQL(", PRIMARY KEY ({})").format(pk_idents)
                    if primary_key_columns
                    else sql.SQL("")
                )
                cur.execute(
                    sql.SQL("CREATE TABLE {} ({}{})").format(
                        final_ident, sql.SQL(", ").join(final_defs), pk_clause
                    )
                )
            else:
                self._reconcile_final(
                    cur, final_schema, final_table, current_schema, existing, primary_key_columns
                )
        self._conn.commit()

    def _reconcile_final(self, cur, schema, table, source_schema, existing, pk_cols):
        final_ident = sql.Identifier(schema, table)

        # Curated extraction-timestamp column — add to a pre-existing table if absent
        # (nullable; historical rows have no value).
        if _CURATED_TS not in existing:
            cur.execute(
                sql.SQL("ALTER TABLE {} ADD COLUMN {} timestamptz").format(
                    final_ident, sql.Identifier(_CURATED_TS)
                )
            )
        if _CURATED_DELETED not in existing:
            cur.execute(
                sql.SQL("ALTER TABLE {} ADD COLUMN {} timestamptz").format(
                    final_ident, sql.Identifier(_CURATED_DELETED)
                )
            )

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
            elif existing[name] != target:
                if _is_widening(existing[name], target) and _widening_alter_keeps_values(
                    existing[name], target
                ):
                    cur.execute(
                        sql.SQL("ALTER TABLE {} ALTER COLUMN {} TYPE {}").format(
                            final_ident, sql.Identifier(name), sql.SQL(target)
                        )
                    )
                elif _is_widening(target, existing[name]):
                    # Destination column is already wider than the source — it can hold
                    # the source's values; leave it as-is.
                    pass
                else:
                    raise PipelineConfigError(
                        f"Incompatible type change for {schema}.{table}.{name}: "
                        f"{existing[name]} -> {target} (not a safe widening)"
                    )

        # Mirror NOT NULL on columns present in both. PK columns are skipped — their
        # nullability is owned by the key. Added columns stay nullable (existing rows
        # have no value), so they're excluded via `name in existing`.
        existing_nn = self._final_not_null(cur, schema, table)
        for name in source_schema.columns:
            if name in pk_cols or name not in existing:
                continue
            src_nn = name in source_schema.not_null
            dst_nn = name in existing_nn
            if src_nn and not dst_nn:
                cur.execute(
                    sql.SQL("SELECT 1 FROM {} WHERE {} IS NULL LIMIT 1").format(
                        final_ident, sql.Identifier(name)
                    )
                )
                if cur.fetchone() is not None:
                    raise PipelineConfigError(
                        f"Cannot set {schema}.{table}.{name} NOT NULL to match source: "
                        f"the final table already contains NULLs (manual intervention required)"
                    )
                cur.execute(
                    sql.SQL("ALTER TABLE {} ALTER COLUMN {} SET NOT NULL").format(
                        final_ident, sql.Identifier(name)
                    )
                )
            elif dst_nn and not src_nn:
                cur.execute(
                    sql.SQL("ALTER TABLE {} ALTER COLUMN {} DROP NOT NULL").format(
                        final_ident, sql.Identifier(name)
                    )
                )
        # Columns are never dropped, but one the source no longer sends must accept NULL:
        # otherwise every insert fails on it, forever. The curated columns are DataRoute's.
        for name in existing_nn - set(source_schema.columns) - set(pk_cols):
            if name in (_CURATED_TS, _CURATED_DELETED):
                continue
            cur.execute(
                sql.SQL("ALTER TABLE {} ALTER COLUMN {} DROP NOT NULL").format(
                    final_ident, sql.Identifier(name)
                )
            )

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
                )

    def _free_index_name(self, cur, schema: str, table: str, name: str) -> None:
        # No index on the current key exists here, so one already under this name is DataRoute's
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
            f"DataRoute needs that name for the unique index on the primary key"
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
            cur.copy_expert(copy_sql.as_string(cur), _CopyLineReader(_lines()))
        self._conn.commit()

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
            sql.SQL("{l}.{c} = {r}.{c}").format(
                l=left, r=right, c=sql.Identifier(c)
            )
            for c in pk_cols
        )

    def _latest_per_key(self, staging_ident, select_sql, key_cols, where_sql=None):
        # One row per PK, most-recent-by-_dr_seq wins — dedups in-batch duplicate keys.
        keys = sql.SQL(", ").join(sql.Identifier(c) for c in key_cols)
        return sql.SQL(
            "SELECT DISTINCT ON ({keys}) {select} FROM {staging} {where} "
            "ORDER BY {keys}, _dr_seq DESC"
        ).format(keys=keys, select=select_sql, staging=staging_ident,
                 where=where_sql or sql.SQL(""))

    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
    ) -> WriteResult:
        final_schema, final_table = self._locate(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        staging_ident = self._staging_ident(staging_table)
        pk = primary_key_columns

        with self._conn.cursor() as cur:
            data_cols = self._data_columns(cur, self._schema, staging_table)
            col_list = sql.SQL(", ").join(sql.Identifier(c) for c in data_cols)

            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(staging_ident))
            staged = cur.fetchone()[0]

            # An empty snapshot is far likelier a source problem (a revoked grant, an RLS
            # policy, a transiently empty view) than a genuinely emptied table, and these
            # modes would remove every row. Refuse before touching anything; a user whose
            # source really is empty clears the destination table themselves.
            removes_rows = write_mode == WriteMode.REPLACE or delete_strategy in (
                DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE
            )
            if staged == 0 and removes_rows:
                live = (
                    sql.SQL(" WHERE {} IS NULL").format(sql.Identifier(_CURATED_DELETED))
                    if write_mode != WriteMode.REPLACE
                    and delete_strategy == DeleteStrategy.SOFT_DELETE
                    else sql.SQL("")
                )
                cur.execute(sql.SQL("SELECT count(*) FROM {}{}").format(final_ident, live))
                existing = cur.fetchone()[0]
                if existing:
                    self._conn.rollback()
                    raise RuntimeError(
                        f"The source returned no rows; refusing to remove the {existing} rows "
                        f"in {final_schema}.{final_table}. If the source really is empty, "
                        f"clear the destination table yourself."
                    )

            deleted = 0
            if write_mode == WriteMode.REPLACE:
                deleted = self._truncate_counted(cur, final_ident)

            ts_col = sql.Identifier(_CURATED_TS)
            insert_cols = sql.SQL("{}, {}").format(col_list, ts_col)
            select_inner = sql.SQL("{}, _dr_extracted_at AS {}").format(col_list, ts_col)

            conflict = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
            update_cols = [c for c in data_cols if c not in pk]
            if write_mode == WriteMode.MERGE:
                # MERGE always refreshes _extracted_at (data freshness), even for an
                # all-PK table where there are no business columns to update.
                set_parts = [
                    sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c)) for c in update_cols
                ]
                set_parts.append(sql.SQL("{0} = EXCLUDED.{0}").format(ts_col))
                if delete_strategy == DeleteStrategy.SOFT_DELETE:
                    # A key present in this snapshot is live again. Gated on the strategy so
                    # an IGNORE pipeline never clears markers a previous config set.
                    set_parts.append(
                        sql.SQL("{} = NULL").format(sql.Identifier(_CURATED_DELETED))
                    )
                action = sql.SQL("DO UPDATE SET {}").format(sql.SQL(", ").join(set_parts))
            else:
                # APPEND / REPLACE dedup on the PK so a reprocessed event or a reset
                # watermark never produces a duplicate row; the first write's
                # _extracted_at is kept.
                action = sql.SQL("DO NOTHING")
            latest = self._latest_per_key(staging_ident, select_inner, pk)
            inserted, updated = self._upsert_counted(
                cur,
                sql.SQL(
                    "INSERT INTO {final} ({cols}) SELECT {cols} FROM ({latest}) s "
                    "ON CONFLICT ({conflict}) {action}"
                ).format(final=final_ident, cols=insert_cols, latest=latest,
                         conflict=conflict, action=action),
            )
            written = inserted + updated

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                deleted += self._delete_absent_from_staging(cur, final_ident, staging_ident, pk)
            elif delete_strategy == DeleteStrategy.SOFT_DELETE:
                # The IS NULL guard keeps this idempotent: without it every run would bump
                # every already-marked row, so the column would report the last run rather
                # than the deletion.
                cur.execute(
                    sql.SQL(
                        "UPDATE {final} f SET {col} = now() "
                        "WHERE f.{col} IS NULL AND NOT EXISTS "
                        "(SELECT 1 FROM {staging} s WHERE {match})"
                    ).format(
                        final=final_ident, col=sql.Identifier(_CURATED_DELETED),
                        staging=staging_ident,
                        match=self._pk_match(pk, sql.SQL("f"), sql.SQL("s")),
                    )
                )
                deleted += cur.rowcount

        self._conn.commit()
        return WriteResult(
            records_written=written, records_skipped=staged - written, bytes_written=0,
            records_inserted=inserted, records_updated=updated, records_deleted=deleted,
        )

    def apply_changes(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        delete_strategy: DeleteStrategy,
        full_snapshot: bool = False,
    ) -> WriteResult:
        if delete_strategy == DeleteStrategy.SOFT_DELETE:
            raise NotImplementedError("SOFT_DELETE is not supported in v1")

        final_schema, final_table = self._locate(stream)
        final_ident = sql.Identifier(final_schema, final_table)
        staging_ident = self._staging_ident(staging_table)
        pk = primary_key_columns

        with self._conn.cursor() as cur:
            data_cols = self._data_columns(cur, self._schema, staging_table)
            col_list = sql.SQL(", ").join(sql.Identifier(c) for c in data_cols)

            ts_col = sql.Identifier(_CURATED_TS)
            insert_cols = sql.SQL("{}, {}").format(col_list, ts_col)
            deleted = 0
            conditions = [sql.SQL("_dr_operation IS DISTINCT FROM 'TRUNCATE'")]
            if delete_strategy == DeleteStrategy.HARD_DELETE:
                # A source TRUNCATE empties the table at that point in the stream: clear the
                # final table and apply only what came after the last one. (IGNORE never
                # propagates deletes, so it skips TRUNCATE like any DELETE.)
                cur.execute(
                    sql.SQL(
                        "SELECT max(_dr_seq) FROM {} WHERE _dr_operation = 'TRUNCATE'"
                    ).format(staging_ident)
                )
                truncated_at = cur.fetchone()[0]
                if truncated_at is not None:
                    deleted += self._truncate_counted(cur, final_ident)
                    conditions.append(sql.SQL("_dr_seq > {}").format(sql.Literal(truncated_at)))
            else:
                conditions.append(sql.SQL("_dr_operation IS DISTINCT FROM 'DELETE'"))
            collapse_filter = sql.SQL("WHERE ") + sql.SQL(" AND ").join(conditions)
            latest = self._latest_per_key(
                staging_ident,
                sql.SQL("{cols}, _dr_extracted_at AS {ts}, _dr_operation").format(
                    cols=col_list, ts=ts_col
                ),
                pk,
                collapse_filter,
            )

            if delete_strategy == DeleteStrategy.HARD_DELETE:
                cur.execute(
                    sql.SQL(
                        "DELETE FROM {final} f WHERE EXISTS "
                        "(SELECT 1 FROM ({latest}) l WHERE l._dr_operation = 'DELETE' AND {match})"
                    ).format(
                        final=final_ident, latest=latest,
                        match=self._pk_match(pk, sql.SQL("f"), sql.SQL("l")),
                    )
                )
                deleted += cur.rowcount

            update_cols = [c for c in data_cols if c not in pk]
            conflict = sql.SQL(", ").join(sql.Identifier(c) for c in pk)
            # Always DO UPDATE — at minimum to refresh _extracted_at on a re-applied key.
            set_parts = [
                sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c)) for c in update_cols
            ]
            set_parts.append(sql.SQL("{0} = EXCLUDED.{0}").format(ts_col))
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
                sent = sql.SQL("NOT ({} = ANY(coalesce(_dr_absent, '{{}}'::text[])))").format(
                    sql.Literal(c)
                )
                flag = sql.Identifier(f"_dr_sent_{i}")
                latest_parts.append(sql.SQL(
                    "first_value({col}) OVER (PARTITION BY {keys} ORDER BY {sent} DESC, _dr_seq DESC) "
                    "AS {col}, bool_or({sent}) OVER (PARTITION BY {keys}) AS {flag}"
                ).format(col=col, keys=keys, sent=sent, flag=flag))
                values.append(sql.SQL("CASE WHEN l.{flag} THEN l.{col} ELSE f.{col} END").format(
                    flag=flag, col=col
                ))
            latest_values = self._latest_per_key(
                staging_ident,
                sql.SQL("{}, _dr_extracted_at AS {}, _dr_operation").format(
                    sql.SQL(", ").join(latest_parts), ts_col
                ),
                pk,
                collapse_filter,
            )
            join_final = (
                sql.SQL("LEFT JOIN {final} f ON {match}").format(
                    final=final_ident, match=self._pk_match(pk, sql.SQL("f"), sql.SQL("l"))
                )
                if omitted else sql.SQL("")
            )
            inserted, updated = self._upsert_counted(
                cur,
                sql.SQL(
                    "INSERT INTO {final} ({cols}) "
                    "SELECT {values}, l.{ts} FROM ({latest}) l {join} "
                    "WHERE l._dr_operation IS DISTINCT FROM 'DELETE' "
                    "ON CONFLICT ({conflict}) {action}"
                ).format(final=final_ident, cols=insert_cols, values=sql.SQL(", ").join(values),
                         ts=ts_col, latest=latest_values, join=join_final,
                         conflict=conflict, action=conflict_action),
            )

            # Staging holds the whole table (snapshot) plus every change since, so a key absent
            # from it was deleted before the snapshot — in a gap no DELETE event survives.
            if full_snapshot and delete_strategy == DeleteStrategy.HARD_DELETE:
                deleted += self._delete_absent_from_staging(cur, final_ident, staging_ident, pk)

        self._conn.commit()
        return WriteResult(
            records_written=inserted + updated, records_skipped=0, bytes_written=0,
            records_inserted=inserted, records_updated=updated, records_deleted=deleted,
        )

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
            sql.SQL(
                "DELETE FROM {final} f WHERE NOT EXISTS "
                "(SELECT 1 FROM {staging} s WHERE {match})"
            ).format(
                final=final_ident, staging=staging_ident,
                match=self._pk_match(pk, sql.SQL("f"), sql.SQL("s")),
            )
        )
        return cur.rowcount

    def _upsert_counted(self, cur, upsert) -> tuple[int, int]:
        # A row the upsert inserted has no deleting transaction yet (xmax = 0); one it updated
        # carries this transaction's id. Counted in the server, so no row comes back here.
        cur.execute(
            sql.SQL(
                "WITH w AS ({} RETURNING (xmax = 0) AS inserted) "
                "SELECT count(*) FILTER (WHERE inserted), count(*) FILTER (WHERE NOT inserted) "
                "FROM w"
            ).format(upsert)
        )
        inserted, updated = cur.fetchone()
        return inserted, updated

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
                staging_tables = [
                    name for (name,) in cur.fetchall() if name.startswith(_STAGING_PREFIX)
                ]
                # The active-pipeline list was read before this listing, so a run claimed
                # in between isn't in it. A live run holds its staging table's advisory lock
                # (prepare_staging_table, until close): the precise in-use test. A DROP
                # blocked behind someone else's lock gives up rather than hang this run.
                cur.execute("SET LOCAL lock_timeout = '5s'")
                dropped = 0
                for name in staging_tables:
                    suffix = name[len(_STAGING_PREFIX):]
                    if suffix in active:
                        continue
                    key = _staging_lock_key(self._schema, name)
                    cur.execute("SELECT pg_try_advisory_lock(%s)", (key,))
                    if not cur.fetchone()[0]:
                        continue
                    try:
                        cur.execute(
                            sql.SQL("DROP TABLE IF EXISTS {}").format(
                                sql.Identifier(self._schema, name)
                            )
                        )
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
                cur.execute(
                    sql.SQL("DROP TABLE IF EXISTS {}").format(self._staging_ident(staging_table))
                )
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def _drop(self, ident) -> None:
        with self._conn.cursor() as cur:
            cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(ident))
        self._conn.commit()

    def cancel(self) -> None:
        # As PostgresSource.cancel. The cancelled statement's transaction rolls back, so a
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
