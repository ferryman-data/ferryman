import io
import json
import logging
import math
import os
import re
import threading
import uuid
from collections.abc import Iterator, Mapping
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any

from ferryman.connectors import local_staging
from ferryman.connectors.base import (
    CURATED,
    DELETED_AT,
    FIRST_SEEN_AT,
    NOT_CHECKED,
    RUN_ID,
    AccessCheck,
    BaseDestination,
    CatalogColumn,
    JsonText,
    SchemaChanges,
    SourceSchema,
    TableDescription,
    WriteResult,
    data_loss,
    exact_text,
    kept_name,
    refuse_lineage_type,
)
from ferryman.connectors.endpoints import CONNECT_TIMEOUT_SECONDS, check_endpoint
from ferryman.connectors.names import upper_snake
from ferryman.enums import DataLossKind, DeleteStrategy, ParameterType, SchemaChangeKind, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value, render
from ferryman.records import Record

log = logging.getLogger(__name__)

_STAGING_PREFIX = "_dr_staging_"
# Snowflake refuses a name past 255 characters, quoted or not (measured).
MAX_NAME_CHARS = 255
# An account identifier: orgname-accountname, or a locator with its region and cloud. It becomes
# the host the connector reaches, so nothing else gets in.
_ACCOUNT = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9_-]+)*")
# The naming choice a pipeline makes (#423), fixed at creation as its table is.
UPPER_SNAKE = "upper_snake"
AS_SOURCE = "as_source"
# A rebuild's markers, kept in the columns' comments as Postgres keeps them, under the product's
# old name: they are stored on users' tables.
_REFILLING = "DataRoute: refilling"
_KEPT = "DataRoute: kept"
# DESC TABLE names an unbounded VARCHAR or BINARY by Snowflake's largest length; both are one
# type here, whatever an account's largest is.
_MAX_VARCHAR = 16_777_216
_MAX_BINARY = 8_388_608
# A NUMBER's scale is at most 37, its precision 38 (measured: NUMBER(38,38) is refused).
_MAX_PRECISION = 38
_MAX_SCALE = 37
# How much a run stages on the worker's disk before uploading it: each PUT and COPY is a round trip
# of a second or more, so a batch of rows each (FERRYMAN_BATCH_SIZE, 1,000 by default) made a large
# load thousands of them.
_SPOOL_BYTES = 64 * 1024 * 1024
# Where a run's files wait on the worker's disk: a locked directory per run (local_staging).
_SPOOL_ROOT = "ferryman-snowflake"
# A JSON number written with an exponent, which PARSE_JSON stores as a DOUBLE (measured:
# 1.234567890123456789e0 reads back as 1.234567890123457e+00).
_EXPONENT = re.compile(r"[0-9][eE][+-]?[0-9]")
# How far from the point a JSON number's digits may reach and still be written out in full: past
# Snowflake's 38 digits a decimal can't hold it anyway.
_PLAIN_DIGITS = 64
_INTEGER_TYPES = ("smallint", "integer", "bigint")


def _qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def _target_type(pg_type: str) -> str:
    # The Snowflake type a source column (named in canonical Postgres types, SourceSchema) is
    # written as (#423). Text has no length (Snowflake stores it the same whatever it declares,
    # so nothing ever widens), and every time keeps nine digits, Snowflake's most, so none is cut.
    t = pg_type.strip().lower()
    if t.endswith("[]") or t in ("json", "jsonb"):
        return "VARIANT"
    if t in _INTEGER_TYPES:
        return "NUMBER(38,0)"
    if t.startswith(("numeric", "decimal")):
        declared = _numeric(t)
        if declared is None:
            return "NUMBER(38,18)"
        p, s = declared
        if s < 0:
            # Postgres rounds to tens or hundreds before the point: p - s digits, all whole.
            return f"NUMBER({min(p - s, _MAX_PRECISION)},0)"
        # A scale past the precision (Postgres allows numeric(3,5)) needs that many digits.
        precision = min(max(p, s), _MAX_PRECISION)
        return f"NUMBER({precision},{min(s, _MAX_SCALE, precision)})"
    if t in ("real", "double precision"):
        return "FLOAT"
    if t == "boolean":
        return "BOOLEAN"
    if t == "date":
        return "DATE"
    if t.startswith("timestamp"):
        return "TIMESTAMP_TZ(9)" if "with time zone" in t and "without" not in t else "TIMESTAMP_NTZ(9)"
    if t.startswith("time") and "with time zone" not in t.replace("without time zone", ""):
        return "TIME(9)"
    if t == "uuid":
        return "VARCHAR(36)"
    if t == "bytea":
        return "BINARY"
    return "VARCHAR"


def _numeric(pg_type: str) -> tuple[int, int] | None:
    # A numeric's declared (precision, scale), the scale signed (Postgres allows numeric(5,-2)),
    # or None when it declares neither.
    found = [int(x) for x in re.findall(r"-?\d+", pg_type)]
    if not found:
        return None
    return found[0], found[1] if len(found) > 1 else 0


def _base(sftype: str) -> str:
    return sftype.split("(", 1)[0].strip().upper()


def _params(sftype: str) -> list[int]:
    m = re.search(r"\(([^)]*)\)", sftype)
    return [int(p) for p in m.group(1).split(",")] if m else []


def _normalized(described: str) -> str:
    # A column's type as DESC TABLE names it, written as _target_type writes types.
    t = described.strip().upper()
    base = _base(t)
    if base in ("VARCHAR", "TEXT", "STRING"):
        n = _params(t)
        return "VARCHAR" if not n or n[0] >= _MAX_VARCHAR else f"VARCHAR({n[0]})"
    if base in ("BINARY", "VARBINARY"):
        n = _params(t)
        return "BINARY" if not n or n[0] >= _MAX_BINARY else f"BINARY({n[0]})"
    return t


def _widening(current: str, target: str) -> bool:
    # Whether ALTER COLUMN can take `current` to `target` with every value kept (measured): a
    # NUMBER to more digits of the same scale, a VARCHAR or BINARY to more length.
    if _base(current) != _base(target):
        return False
    base = _base(current)
    c, t = _params(current), _params(target)
    if base == "NUMBER":
        return len(c) == 2 and len(t) == 2 and c[1] == t[1] and t[0] > c[0]
    if base in ("VARCHAR", "BINARY"):
        return bool(c) and (not t or t[0] > c[0])
    return False


def _convert(expr: str, sftype: str, try_: bool = False) -> str:
    # A staged value (text) as the column's type. Times are ISO 8601, which Snowflake reads in
    # its AUTO format; a zoned one is stored in UTC. The TRY_ form is NULL for a value that
    # doesn't convert, which names the column a failed conversion came from.
    t = try_ and "TRY_" or ""
    base = _base(sftype)
    p = _params(sftype)
    match base:
        case "NUMBER":
            precision, scale = (p + [38, 0])[:2] if p else (38, 0)
            return f"{t}TO_NUMBER({expr}, {precision}, {scale})"
        case "FLOAT" | "DOUBLE" | "REAL":
            return f"{t}TO_DOUBLE({expr})"
        case "BOOLEAN":
            return f"{t}TO_BOOLEAN({expr})"
        case "DATE":
            return f"{t}TO_DATE({expr})"
        case "TIMESTAMP_TZ":
            return f"CONVERT_TIMEZONE('UTC', {t}TO_TIMESTAMP_TZ({expr}))"
        case "TIMESTAMP_NTZ":
            return f"{t}TO_TIMESTAMP_NTZ({expr})"
        case "TIMESTAMP_LTZ":
            return f"{t}TO_TIMESTAMP_LTZ({expr})"
        case "TIME":
            return f"{t}TO_TIME({expr})"
        case "VARIANT" | "OBJECT" | "ARRAY":
            parsed = f"{t}PARSE_JSON({expr})"
            return parsed if base == "VARIANT" else f"{parsed}::{base}"
        case "BINARY":
            return f"{t}TO_BINARY({expr}, 'HEX')"
        case "VARCHAR":
            return expr
        case _:
            return f"{t}CAST({expr} AS {sftype})"


def _text(value) -> str | None:
    # A source value as the text staging holds, in the form _convert reads.
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (datetime, time)):
        return exact_text(value, 9)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, dict)):
        return json.dumps(value, default=str)
    return str(value)


def _json(value) -> str:
    # A value inside a VARIANT, as JSON text: a decimal a number with every digit (json.dumps made
    # it a string), a JsonText the document itself (it made it a string holding the document).
    if value is None:
        return "null"
    if isinstance(value, JsonText):
        return _plain_numbers(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return json.dumps(str(value))
        if abs(value.adjusted()) > _PLAIN_DIGITS:
            # Too long for any decimal Snowflake keeps (1e1000000000 would be a billion
            # characters): as written, for PARSE_JSON to keep or refuse.
            return str(value)
        return format(value, "f")
    if isinstance(value, float):
        # JSON has no NaN or infinity: their names, as strings.
        return repr(value) if math.isfinite(value) else json.dumps(repr(value))
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_json(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(str(k))}:{_json(v)}" for k, v in value.items()) + "}"
    if isinstance(value, datetime) and value.tzinfo is not None:
        # One instant, one text: a snapshot's offset is the session's, CDC's the server's.
        value = value.astimezone(timezone.utc)
    return json.dumps(_text(value))


def _plain_numbers(text: str) -> str:
    # JSON text with every number written without an exponent, which PARSE_JSON keeps exactly
    # (as a decimal) where it makes one with an exponent a DOUBLE. Text with none is kept as it is;
    # text that isn't JSON is left for PARSE_JSON to refuse.
    if not _EXPONENT.search(text):
        return str(text)
    try:
        parsed = json.loads(text, parse_float=Decimal, object_pairs_hook=_unique_keys)
    except ValueError:
        # Not JSON, or an object with a key twice (Postgres's json keeps both, json.loads the
        # last): as it is, for PARSE_JSON to refuse as it refuses any such document.
        return str(text)
    return _json(parsed)


def _unique_keys(pairs: list) -> dict:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a key twice")
    return dict(pairs)


def _element(raw: str, element_type: str):
    # One element of a Postgres array literal, as the Python value a snapshot reads.
    if element_type in _INTEGER_TYPES:
        return int(raw)
    if element_type.startswith(("numeric", "decimal")):
        return Decimal(raw)
    if element_type in ("real", "double precision"):
        return float(raw)
    if element_type == "boolean":
        return raw in ("t", "true")
    if element_type in ("json", "jsonb"):
        return JsonText(raw)
    if element_type == "bytea":
        # \x and its hex, where a snapshot reads bytes.
        return bytes.fromhex(raw[2:]) if raw.startswith("\\x") else raw
    return _clock(raw, element_type)


def _clock(raw: str, pg_type: str):
    # Postgres's text of a date or time (2024-01-02 03:04:05+00, 09:30:00+02), which CDC carries,
    # as the value a snapshot reads; any other text (infinity) as it is.
    try:
        if pg_type.startswith("timestamp"):
            return datetime.fromisoformat(raw)
        if pg_type.startswith("time"):
            return time.fromisoformat(raw)
        if pg_type == "date":
            return date.fromisoformat(raw)
    except ValueError:
        pass
    return raw


def _pg_array(text: str, element_type: str) -> list:
    # A Postgres array literal ({1,2}, {{"a b",NULL}}), which CDC carries where a snapshot reads a
    # list. ValueError when it isn't one.
    s = text.strip()
    if s.startswith("["):  # explicit bounds: [0:1]={1,2}, which a snapshot's list drops too
        s = s[s.index("=") + 1 :]
    # Each element type names its delimiter; of the built-in ones, only box's isn't a comma.
    delimiter = ";" if element_type == "box" else ","
    stops = delimiter + "}"
    pos = 0

    def parse() -> list:
        nonlocal pos
        if s[pos] != "{":
            raise ValueError("not an array")
        pos += 1
        out: list = []
        if s[pos] == "}":
            pos += 1
            return out
        while True:
            if s[pos] == "{":
                out.append(parse())
            elif s[pos] == '"':
                pos += 1
                chars = []
                while s[pos] != '"':
                    if s[pos] == "\\":
                        pos += 1
                    chars.append(s[pos])
                    pos += 1
                pos += 1
                out.append(_element("".join(chars), element_type))
            else:
                start = pos
                while s[pos] not in stops:
                    pos += 1
                raw = s[start:pos].strip()
                out.append(None if raw.upper() == "NULL" else _element(raw, element_type))
            if s[pos] == delimiter:
                pos += 1
            elif s[pos] == "}":
                pos += 1
                return out
            else:
                raise ValueError("not an array")

    try:
        result = parse()
    except (IndexError, ArithmeticError) as exc:
        raise ValueError("not an array") from exc
    if s[pos:].strip():
        raise ValueError("not an array")
    return result


def _staged(column: str, value, pg_type: str) -> str | None:
    # A source value as the text its staging column holds, by the source column's type. CDC carries
    # some values as Postgres's text where a snapshot reads Python's: an array as its literal, a
    # bytea as \x and its hex.
    t = pg_type.strip().lower()
    if value is None:
        text = None
    elif t in ("json", "jsonb"):
        text = _plain_numbers(value) if isinstance(value, str) else _json(value)
    elif t.endswith("[]"):
        if isinstance(value, str) and not isinstance(value, JsonText):
            try:
                value = _pg_array(value, t[:-2])
            except (ValueError, ArithmeticError):
                raise PipelineConfigError(f"A value of column {column} isn't a {pg_type} array") from None
        text = _json(value)
    elif t.startswith("time") and "with time zone" in t and isinstance(value, str):
        # Kept as text (VARCHAR), so CDC's 09:30:00+02 is written as a snapshot's 09:30:00+02:00.
        text = _text(_clock(value, t))
    elif t == "bytea" and isinstance(value, str) and value.startswith("\\x"):
        text = value[2:]
    else:
        text = _text(value)
    if text is not None:
        # Checked here: a COPY that fails on one names no column, and is retried.
        if t == "bytea" and len(text) // 2 > _MAX_BINARY:
            raise PipelineConfigError(f"A value of column {column} is larger than Snowflake's {_MAX_BINARY} bytes")
        if len(text) > _MAX_VARCHAR // 4 and len(text.encode()) > _MAX_VARCHAR:
            raise PipelineConfigError(f"A value of column {column} is larger than Snowflake's {_MAX_VARCHAR} bytes")
    return text


def _private_key(text: str, passphrase: str | None) -> bytes:
    # The key as PKCS#8 DER, from the PEM a user pastes: a password field drops its line breaks,
    # so the body is taken whole between the markers and wrapped again. A bare body, with no
    # markers, is read as the DER it encodes, which says itself whether it is PKCS#8, encrypted
    # PKCS#8 or PKCS#1.
    import base64
    import binascii

    from cryptography.hazmat.primitives import serialization

    raw = text.strip()
    password = passphrase.encode() if passphrase else None
    m = re.search(r"-----BEGIN ([A-Z ]+)-----(.*?)-----END \1-----", raw, re.S)
    try:
        if m:
            label, body = m.group(1), re.sub(r"\s+", "", m.group(2))
            lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
            pem = f"-----BEGIN {label}-----\n{lines}\n-----END {label}-----\n".encode()
            key = serialization.load_pem_private_key(pem, password=password)
        else:
            der = base64.b64decode(re.sub(r"\s+", "", raw), validate=True)
            key = serialization.load_der_private_key(der, password=password)
    except (ValueError, TypeError, binascii.Error):
        # Never the key, nor cryptography's message about it.
        raise PipelineConfigError(
            "The private key isn't a readable PEM private key, or its passphrase is wrong"
        ) from None
    return key.private_bytes(
        serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


# The lineage columns a pipeline may choose (#451), with their types.
_LINEAGE_TYPES = {RUN_ID: "VARCHAR(36)", FIRST_SEEN_AT: "TIMESTAMP_TZ(9)"}


# "_before_yyyymmdd" and "_nnn".
_KEPT_TAIL = 20


def _kept_name(column: str, taken: set[str], upper: bool) -> str:
    # The column cut to leave room for the date and a number after it, whatever the number.
    return kept_name(column, taken, lambda column, tail: column[: MAX_NAME_CHARS - _KEPT_TAIL], upper=upper)


# How a SQL step's text reads a parameter (#582): the session variable run_sql set, as its type.
_PARAMETER_TYPES = {
    ParameterType.TEXT: "VARCHAR",
    ParameterType.INTEGER: "BIGINT",
    ParameterType.NUMBER: "NUMBER(38, 10)",
    ParameterType.DATE: "DATE",
    ParameterType.TIMESTAMP: "TIMESTAMP_TZ",
    ParameterType.BOOLEAN: "BOOLEAN",
}


def _read_parameter(number: int, kind: ParameterType) -> str:
    return f"($FERRYMAN_P{number}::{_PARAMETER_TYPES[kind]})"


def _null_parameter(kind: ParameterType) -> str:
    return f"(NULL::{_PARAMETER_TYPES[kind]})"


class SnowflakeDestination(BaseDestination):
    name = "snowflake"
    display_name = "Snowflake"
    supported_write_modes = [WriteMode.APPEND, WriteMode.MERGE, WriteMode.REPLACE]
    supported_delete_strategies = [DeleteStrategy.IGNORE, DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE]
    database_settings = {"account": None, "database": None}
    namespace_key = "schema"
    namespace_label = "Schema"
    default_namespace = "PUBLIC"
    namespace_creatable = True
    max_name_chars = MAX_NAME_CHARS
    target_schema = {
        "type": "object",
        "properties": {
            "names": {
                "type": "string",
                "title": "Names",
                "enum": [UPPER_SNAKE, AS_SOURCE],
                "default": UPPER_SNAKE,
                "x-enum-titles": {UPPER_SNAKE: "Upper snake case", AS_SOURCE: "As in the source"},
                # How source names become the table's: the SPA writes the default table name by it
                # (web/src/lib/names.ts), as default_table does here.
                "x-names": True,
                "description": (
                    "Upper snake case (ORDER_ID) is Snowflake's own, and can be queried without quotes; as in the "
                    "source (orderId) keeps every name as the source has it, quoted. Applies to the columns and to "
                    "the default table name. Fixed once the pipeline is created."
                ),
            },
            "namespace": {
                "type": "string",
                "title": "Schema",
                "minLength": 1,
                "examples": ["SALES"],
                "description": "Schema the table is written to, as Snowflake holds it. Defaults to the connection's.",
            },
            "table": {
                "type": "string",
                "title": "Table",
                "minLength": 1,
                "examples": ["ORDERS"],
                "x-default-from": "source.stream",
                "description": "Table the rows are written to, used as typed. Defaults to the source table's name.",
            },
        },
        "additionalProperties": False,
    }
    config_schema = {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "title": "Account",
                "examples": ["myorg-myaccount"],
                "description": "Account identifier (orgname-accountname), as Snowsight's account menu copies it.",
            },
            "database": {
                "type": "string",
                "title": "Database",
                "examples": ["ANALYTICS"],
            },
            "schema": {
                "type": "string",
                "title": "Schema",
                "examples": ["PUBLIC"],
                "x-pair": True,
                "description": "Schema to write tables into, as Snowflake holds it. Defaults to PUBLIC.",
            },
            "warehouse": {
                "type": "string",
                "title": "Warehouse",
                "examples": ["LOADING_WH"],
                "description": "Warehouse that runs the loads. Each run resumes it if it is suspended.",
            },
            "role": {
                "type": "string",
                "title": "Role",
                "examples": ["LOADER"],
                "x-pair": True,
                "description": "Role to use. Defaults to the user's default role.",
            },
            "user": {
                "type": "string",
                "title": "User",
                "examples": ["FERRYMAN"],
                "x-group": "credentials",
                "description": "User that signs in with the key pair: a service user (TYPE = SERVICE).",
            },
            "private_key": {
                "type": "string",
                "title": "Private key",
                "x-secret": True,
                "x-group": "credentials",
                "description": "The user's PKCS#8 private key in PEM, pasted whole with its BEGIN and END lines. Stored encrypted; never returned.",
                "x-width": "full",
                "x-multiline": True,
            },
            "private_key_passphrase": {
                "type": "string",
                "title": "Private key passphrase",
                "x-secret": True,
                "x-group": "credentials",
                "description": "The key's passphrase, if it is encrypted. Stored encrypted; never returned.",
            },
        },
        "required": ["account", "database", "warehouse", "user", "private_key"],
        "additionalProperties": False,
    }

    def __init__(self, **settings) -> None:
        super().__init__(**settings)
        self._conn: Any = None
        self._schema = self.default_namespace
        self._database = ""
        # Per staging table: where it merges to, the source columns and their names in the
        # table, the temporary stage its files go through and the next row's sequence.
        self._stages: dict[str, dict] = {}
        self._canceled = False
        # Held by cancel() and around a COMMIT, so a cancel either comes before the commit and
        # stops it, or after it has committed (_commit).
        self._commit_lock = threading.Lock()
        self._latest_ident = ""

    # Names -------------------------------------------------------------------------------------

    def _upper(self) -> bool:
        return (self.target_options or {}).get("names", UPPER_SNAKE) == UPPER_SNAKE

    @classmethod
    def default_table(cls, stream: str, target_options: dict) -> str:
        if (target_options or {}).get("names", UPPER_SNAKE) == UPPER_SNAKE:
            return upper_snake(stream) or stream
        return stream

    def column_name(self, name: str) -> str:
        return (upper_snake(name) or name) if self._upper() else name

    def name_problems(self, columns) -> list[str]:
        problems: list[str] = []
        curated = {self.curated_name(c) for c in self.reserved_columns()}
        for column in columns:
            # Any case: Snowflake holds the unquoted staging columns in upper case (_DR_SEQ).
            if column.lower().startswith("_dr_"):
                problems.append(
                    f"source has a column named {column}; the _dr_ prefix is reserved for Ferryman's staging columns"
                )
            elif self.column_name(column) in curated:
                problems.append(
                    f"source has a column named {column}, which collides with a curated "
                    f"column Ferryman writes to the final table"
                )
        if not self._upper():
            return problems
        seen: dict[str, str] = {}
        for column in columns:
            out = upper_snake(column)
            if len(column) > MAX_NAME_CHARS:
                # Staged under its own name, which Snowflake refuses past its limit.
                problems.append(
                    f"Column {column[:30]}… is {len(column)} characters, more than Snowflake's {MAX_NAME_CHARS}: "
                    f"leave it out"
                )
            elif out is None:
                problems.append(
                    f"Column {column} has no upper snake case form (Snowflake's unquoted names are ASCII letters, "
                    f"digits and underscores): set the pipeline's names to as in the source"
                )
            elif out in seen:
                problems.append(
                    f"Columns {seen[out]} and {column} are both {out} in upper snake case: rename one at the "
                    f"source, leave one out, or set the pipeline's names to as in the source"
                )
            else:
                seen[out] = column
        return problems

    def _soft(self) -> bool:
        return DELETED_AT in self.curated_columns

    def curated_name(self, name: str) -> str:
        # Upper case keeps the underscore: upper snake case would make _run_id RUN_ID.
        return name.upper() if self._upper() else name

    def _curated(self) -> tuple[str, str]:
        return self.curated_name("_extracted_at"), self.curated_name(DELETED_AT)

    def _lineage(self) -> list[tuple[str, str, bool]]:
        # The lineage columns this pipeline writes (#451), by their names in the table, each with
        # what an insert gives it (from the latest rows' `l`) and whether an update rewrites it:
        # `_run_id` wherever `_extracted_at` is written; `_first_seen_at` once, on insert, never
        # again. The run id is the control plane's uuid, checked as one before it is put in the
        # statement.
        out = []
        if RUN_ID in self.curated_columns:
            run = "NULL" if self.run_id is None else f"'{uuid.UUID(self.run_id)}'"
            out.append((self.curated_name(RUN_ID), run, True))
        if FIRST_SEEN_AT in self.curated_columns:
            out.append((self.curated_name(FIRST_SEEN_AT), "l._dr_ts", False))
        return out

    def _lineage_insert(self) -> tuple[str, str]:
        # The lineage columns an insert names, and their values: each starting with a comma.
        lineage = self._lineage()
        return "".join(f", {_qi(n)}" for n, _, _ in lineage), "".join(f", {v}" for _, v, _ in lineage)

    # Connection --------------------------------------------------------------------------------

    @classmethod
    def lossy_columns(cls, columns: dict[str, str], key: list[str]) -> list[dict]:
        # A numeric whose scale is past the NUMBER its type maps to (an unbounded one becomes
        # NUMBER(38,18)) is rounded there; every time keeps its digits (nine).
        out = []
        for name, src_type in columns.items():
            target = _target_type(src_type)
            if _base(target) == "NUMBER" and src_type.strip().lower().startswith(("numeric", "decimal")):
                declared = _numeric(src_type.strip().lower())
                if declared is None or declared[1] > _params(target)[1]:
                    out.append(data_loss(name, DataLossKind.NUMERIC_ROUNDED, src_type, target, name in key))
        return out

    def connect(self, config: dict) -> None:
        # The driver otherwise asks the cloud metadata services (169.254.169.254: EC2, Azure managed
        # identity, GCE) what it runs on, for its telemetry to Snowflake (measured with 5.2.0). An
        # operator who wants it can set the variable to false.
        os.environ.setdefault("SNOWFLAKE_DISABLE_PLATFORM_DETECTION", "true")
        import snowflake.connector

        account = (config.get("account") or "").strip()
        if not _ACCOUNT.fullmatch(account):
            raise PipelineConfigError("The account isn't a Snowflake account identifier (orgname-accountname)")
        # Not pinned to the checked address, as SQL Server: the connector makes its own TLS
        # connections to the account's host by name.
        check_endpoint(f"{account.lower()}.snowflakecomputing.com", 443, destination=True)
        self._schema = config.get("schema") or self.default_namespace
        key = _private_key(config["private_key"], config.get("private_key_passphrase"))
        try:
            self._conn = snowflake.connector.connect(
                account=account,
                user=config["user"],
                private_key=key,
                role=config.get("role") or None,
                warehouse=config["warehouse"],
                database=config["database"],
                login_timeout=CONNECT_TIMEOUT_SECONDS,
                application="Ferryman",
                client_session_keep_alive=False,
                enable_server_session_keep_alive_auto_detection=False,
                # The account's zone is the default (America/Los_Angeles on a trial): UTC, so a
                # zoned time is stored and compared as one instant whatever the account says.
                # A table with ERROR_LOGGING = TRUE would have a MERGE skip the rows it can't write
                # and succeed; opted out, the statement fails (measured: a session parameter).
                session_parameters={
                    "TIMEZONE": "UTC",
                    "QUOTED_IDENTIFIERS_IGNORE_CASE": False,
                    "OPT_OUT_ERROR_LOGGING": True,
                },
            )
        except snowflake.connector.errors.DatabaseError as exc:
            # A refused sign-in (390xxx) is the connection's to fix; its message names no secret.
            if getattr(exc, "errno", None) and 390000 <= int(exc.errno) < 391000:
                raise PipelineConfigError(f"Snowflake refused the sign-in: {exc.msg}") from None
            raise
        # A database or warehouse the role can't use isn't an error at sign-in: the session just
        # has none, and every statement after fails on a missing object.
        database, warehouse = self._rows("SELECT CURRENT_DATABASE(), CURRENT_WAREHOUSE()")[0]
        if database is None or warehouse is None:
            missing = "database" if database is None else "warehouse"
            raise PipelineConfigError(
                f"The {missing} {config['database'] if database is None else config['warehouse']} doesn't exist, "
                f"or the role can't use it: grant it USAGE"
            )
        self._database = database

    def access_checks(self) -> list[AccessCheck]:
        # connect() already refuses a database or warehouse the role may not use. What the role may
        # create in its schema is not asked here: the grants would have to be read role by role
        # through its hierarchy, unproven against a real account, and it is never tried by writing.
        return [
            AccessCheck(
                "May create tables in its schema",
                NOT_CHECKED,
                "Ferryman does not ask Snowflake what a role may create. Its first run says so if it may not.",
            )
        ]

    def connect_for_namespaces(self, config: dict) -> None:
        self.connect(config)

    def _rows(self, sql: str, params=None) -> list:
        cur = self._conn.cursor()
        try:
            return cur.execute(sql, params).fetchall()
        finally:
            cur.close()

    def _run(self, sql: str, params=None) -> int:
        cur = self._conn.cursor()
        try:
            cur.execute(sql, params)
            return cur.rowcount or 0
        finally:
            cur.close()

    runs_sql = True

    def run_sql(self, sql: str, values: Mapping[str, Value] | None = None) -> int | None:
        # The driver splits the text into statements and sends them one after another, inside one
        # BEGIN … COMMIT. DDL commits by itself in Snowflake, whatever transaction it is in, so a
        # step canceled between two statements sends no more of them, as _ddl sends none.
        import snowflake.connector

        # A name the text gives without a schema is the connection's schema's, as a pipeline's
        # tables are. A schema nothing has made yet leaves the session without one, and the text
        # may be what creates it.
        try:
            self._run(f"USE SCHEMA {_qi(self._database)}.{_qi(self._schema)}")
        except snowflake.connector.errors.ProgrammingError:
            pass
        # A parameter is a variable of this session, read where the text named it: its value is
        # bound to a SET of its own, never put into the text.
        text, held = render(sql, values, _read_parameter, _null_parameter)
        rows: int | None = None
        self._run("BEGIN")
        try:
            for number, value in enumerate(held):
                self._run(f"SET FERRYMAN_P{number} = %s", (value,))
            statements = self._conn.execute_stream(io.StringIO(text))
            while True:
                if self._canceled:
                    raise RuntimeError("The Snowflake SQL was canceled")
                cur = next(statements, None)
                if cur is None:
                    break
                rows = cur.rowcount
                cur.close()
            self._commit()
        except snowflake.connector.errors.ProgrammingError as exc:
            self._run("ROLLBACK")
            raise PipelineConfigError(exc.msg or str(exc)) from None
        except BaseException:
            self._run("ROLLBACK")
            raise
        return rows if rows is not None and rows >= 0 else None

    def cancel(self) -> None:
        # Safe from another thread (the connector's connections may be shared between threads):
        # every query of this session stops, and the call the run's thread is in raises.
        # Staged rows wait on the worker's disk between uploads, so a run also stops before its next.
        with self._commit_lock:
            self._canceled = True
        conn = self._conn
        if conn is None or conn.session_id is None:
            return
        try:
            conn.cursor().execute("SELECT SYSTEM$CANCEL_ALL_QUERIES(%s)", (conn.session_id,))
        except Exception:
            log.warning("Could not cancel the Snowflake session's queries", exc_info=True)

    def _ddl(self, sql: str) -> None:
        # A schema change commits by itself, so a run canceled between them makes no more; each
        # step it made leaves a state the next run finishes from (_reconcile, _kept_for).
        if self._canceled:
            raise RuntimeError("The Snowflake write was canceled")
        self._run(sql)

    def _commit(self) -> None:
        # A run canceled between its statements (its claim lost while none was running) rolls
        # back rather than commit over a newer run's rows.
        # The lock covers only the check: a cancel from here on stops the COMMIT itself if it comes
        # in time, and never waits for one (the heartbeat's thread calls it). A cancel landing
        # between the check and the COMMIT's arrival can't stop it, as on every destination: the
        # write is keyed, so a retry rewrites it.
        with self._commit_lock:
            canceled = self._canceled
        if canceled:
            self._run("ROLLBACK")
            raise RuntimeError("The Snowflake write was canceled")
        self._run("COMMIT")

    def close(self) -> None:
        for info in self._stages.values():
            self._discard_spool(info)
            local_staging.release(info["dir"], info["lock"])
        self._stages.clear()
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    # Namespaces and the Catalog -----------------------------------------------------------------

    def list_namespaces(self) -> list[str]:
        return sorted(row[1] for row in self._rows("SHOW SCHEMAS") if row[1] != "INFORMATION_SCHEMA")

    def create_namespace(self, name: str) -> None:
        self._run(f"CREATE SCHEMA IF NOT EXISTS {_qi(name)}")

    def _in_schema(self, namespace: str) -> str:
        # Qualified with the database: SHOW COLUMNS refuses a schema alone (measured: "Must specify
        # the full search path starting from database"), though SHOW TABLES takes one.
        return f"IN SCHEMA {_qi(self._database)}.{_qi(namespace)}"

    def describe_table(self, namespace: str, table: str) -> TableDescription | None:
        described = self._describe(namespace, table)
        if described is None:
            return None
        found = self._rows(f"SHOW TABLES LIKE {_literal(table)} {self._in_schema(namespace)}")
        info = next((row for row in found if row[1] == table), None)
        columns = [CatalogColumn(name=row[0], type=row[1], nullable=row[3] == "Y") for row in described]
        return TableDescription(
            columns=columns,
            key=[row[0] for row in described if row[5] == "Y"],
            rows=info[7] if info else None,
            bytes=info[8] if info else None,
        )

    def _describe(self, schema: str, table: str) -> list | None:
        import snowflake.connector

        try:
            return self._rows(f"DESC TABLE {_qi(schema)}.{_qi(table)}")
        except snowflake.connector.errors.ProgrammingError as exc:
            if exc.errno == 2003:  # does not exist or not authorized
                return None
            raise

    def _columns(self, schema: str, table: str) -> dict[str, dict]:
        described = self._describe(schema, table) or []
        return {
            row[0]: {
                "type": _normalized(row[1]),
                "nullable": row[3] == "Y",
                "pk": row[5] == "Y",
                "comment": row[9] or "",
            }
            for row in described
            if row[2] == "COLUMN"
        }

    # Staging -----------------------------------------------------------------------------------

    def _ident(self, schema: str, table: str) -> str:
        return f"{_qi(schema)}.{_qi(table)}"

    def prepare_staging_table(
        self,
        staging_table: str,
        stream: str,
        current_schema: SourceSchema,
        primary_key_columns: list[str],
        type_change: TypeChangePolicy = TypeChangePolicy.STOP,
    ) -> SchemaChanges:
        # Reserved names too, by the names the table has (name_problems), as pre-flight checks them.
        problems = self.name_problems(current_schema.columns)
        if problems:
            raise PipelineConfigError("; ".join(problems))
        schema, table = self._schema, stream
        names = {c: self.column_name(c) for c in current_schema.columns}
        pk = [names.get(c, c) for c in primary_key_columns]
        ts, deleted = self._curated()

        # Temporary: they last as long as this session, so no other run sees them, nothing has to
        # lock them, and a run that dies leaves none behind.
        stage = f"_dr_stage_{staging_table.removeprefix(_STAGING_PREFIX)}"
        staging = self._ident(self._schema, staging_table)
        defs = [f"{_qi(c)} VARCHAR" for c in current_schema.columns] + [
            "_dr_extracted_at VARCHAR",
            "_dr_operation VARCHAR",
            # The columns an event did not carry, as a JSON array; NULL when it is complete.
            "_dr_absent VARCHAR",
            "_dr_seq NUMBER(38,0)",
        ]
        self._run(f"CREATE OR REPLACE TEMPORARY TABLE {staging} ({', '.join(defs)})")
        self._run(f"CREATE OR REPLACE TEMPORARY STAGE {self._ident(self._schema, stage)}")
        earlier = self._stages.pop(staging_table, None)
        if earlier is not None:
            self._discard_spool(earlier)
            local_staging.release(earlier["dir"], earlier["lock"])
        spool_dir, spool_lock = local_staging.take(_SPOOL_ROOT, staging_table)
        self._stages[staging_table] = {
            "dir": spool_dir,
            "lock": spool_lock,
            "stage": stage,
            "columns": list(current_schema.columns),
            "types": dict(current_schema.columns),
            "names": names,
            "seq": 0,
            # The file being written on the worker's disk, its size, and how many are uploaded.
            "spool": None,
            "spooled": 0,
            "uploaded": 0,
        }

        existing = self._columns(schema, table)
        if not existing:
            cols = [
                f"{_qi(names[c])} {_target_type(t)}{' NOT NULL' if names[c] in pk else ''}"
                for c, t in current_schema.columns.items()
            ]
            cols.append(f"{_qi(ts)} TIMESTAMP_TZ(9) NOT NULL")
            if self._soft():
                cols.append(f"{_qi(deleted)} TIMESTAMP_TZ(9)")
            cols += [
                f"{_qi(self.curated_name(n))} {kind}" for n, kind in _LINEAGE_TYPES.items() if n in self.curated_columns
            ]
            if pk:
                # Informational, as every Snowflake key is: the merge is what keeps one row a key.
                cols.append(f"PRIMARY KEY ({', '.join(_qi(c) for c in pk)})")
            self._run(f"CREATE TABLE IF NOT EXISTS {self._ident(schema, table)} ({', '.join(cols)})")
            return SchemaChanges()
        return self._reconcile(schema, table, current_schema, names, existing, pk, type_change)

    def _reconcile(self, schema, table, source_schema, names, existing, pk, type_change) -> SchemaChanges:
        final = self._ident(schema, table)
        ts, deleted = self._curated()
        changes: list[dict] = []
        # _deleted_at only for a pipeline that soft-deletes (#450); one the table already has is kept.
        for curated in (ts, deleted) if self._soft() else (ts,):
            if curated not in existing:
                self._ddl(f"ALTER TABLE {final} ADD COLUMN {_qi(curated)} TIMESTAMP_TZ(9)")
        # The lineage columns it chose (#451), NULL in the rows already there.
        for n, kind in _LINEAGE_TYPES.items():
            if n in self.curated_columns and self.curated_name(n) in existing:
                held = existing[self.curated_name(n)]["type"]
                refuse_lineage_type(f"{schema}.{table}", self.curated_name(n), held, kind)
            if n in self.curated_columns and self.curated_name(n) not in existing:
                self._ddl(f"ALTER TABLE {final} ADD COLUMN {_qi(self.curated_name(n))} {kind}")
        for column, src_type in source_schema.columns.items():
            name = names[column]
            target = _target_type(src_type)
            if name not in existing:
                kept = self._kept_for(existing, name)
                if kept is not None:
                    # A rebuild stopped between renaming the old column and adding the new: finished.
                    self._add_refilling(final, name, target)
                    changes.append(
                        {"column": name, "change": SchemaChangeKind.KEPT_AS.value, "to": target, "kept_as": kept}
                    )
                    continue
                self._ddl(f"ALTER TABLE {final} ADD COLUMN {_qi(name)} {target}")
                changes.append({"column": name, "change": SchemaChangeKind.ADDED.value, "to": target})
                continue
            current = existing[name]["type"]
            if current == target or _widening(target, current):
                # The same type, or one that already holds every value of the source's. A rebuild that
                # marked the column and stopped before renaming it leaves its mark: cleared.
                if existing[name]["comment"].startswith(_KEPT):
                    self._ddl(f"ALTER TABLE {final} ALTER COLUMN {_qi(name)} UNSET COMMENT")
                continue
            if _widening(current, target):
                self._ddl(f"ALTER TABLE {final} ALTER COLUMN {_qi(name)} SET DATA TYPE {target}")
                changes.append(
                    {"column": name, "change": SchemaChangeKind.WIDENED.value, "from": current, "to": target}
                )
                continue
            changes.append(self._rebuild(schema, table, name, current, target, pk, type_change, set(names.values())))
        now = self._columns(schema, table)
        replaced = self._take_key(schema, table, now, pk)
        if replaced:
            changes.append(replaced)
        # Nullable but for the key and _extracted_at: a NOT NULL left by an earlier key, a kept
        # column or the table's maker fails every row without a value there.
        for c, info in now.items():
            if not info["nullable"] and c not in pk and c != ts:
                self._ddl(f"ALTER TABLE {final} ALTER COLUMN {_qi(c)} DROP NOT NULL")
        mapped = set(names.values())
        refill = [n for n in mapped if now.get(n, {}).get("comment", "").startswith(_REFILLING)]
        own = {self.curated_name(c) for c in CURATED}
        not_in_source = [
            c for c, info in now.items() if c not in mapped and c not in own and not info["comment"].startswith(_KEPT)
        ]
        return SchemaChanges(
            changes=changes, refill=refill, not_in_source=not_in_source, not_written=self.not_written(now, mapped)
        )

    def _take_key(self, schema, table, columns, pk) -> dict | None:
        # Declares the pipeline's key, which Snowflake doesn't enforce, once the table holds no two
        # rows with one value of it; the declared key is what says a table was checked, so a table
        # whose key already is the pipeline's is never scanned. Returns the change when it replaced
        # another key.
        declared = [c for c, info in columns.items() if info["pk"]]
        if not pk or set(declared) == set(pk):
            return None
        final = self._ident(schema, table)
        keyed = " AND ".join(f"{_qi(c)} IS NOT NULL" for c in pk)
        group = ", ".join(_qi(c) for c in pk)
        doubled = self._count(
            f"SELECT COUNT(*) FROM (SELECT 1 FROM {final} WHERE {keyed} GROUP BY {group} HAVING COUNT(*) > 1)"
        )
        if doubled:
            # Snowflake's MERGE would update every such row and the rest would stay: never a value.
            raise PipelineConfigError(
                f"{schema}.{table} has {doubled} values of the key ({', '.join(pk)}) held by more than one row: "
                f"remove the extra rows, or choose a key that is unique there"
            )
        if declared:
            self._ddl(f"ALTER TABLE {final} DROP PRIMARY KEY")
        self._ddl(f"ALTER TABLE {final} ADD PRIMARY KEY ({group})")
        if not declared:
            return None
        return {
            "column": ", ".join(pk),
            "change": SchemaChangeKind.KEY_REPLACED.value,
            "from": ", ".join(declared),
            "to": ", ".join(pk),
        }

    @staticmethod
    def _kept_for(columns, name: str) -> str | None:
        # The column a rebuild of `name` renamed, found by the mark it put on it first.
        mark = f"{_KEPT}: the values of {name} before its type changed from "
        return next((c for c, info in columns.items() if info["comment"].startswith(mark)), None)

    def _add_refilling(self, final: str, name: str, target: str) -> None:
        # Added with its mark in one statement, so no state has the column without it.
        refilling = f"{_REFILLING} from the source after its type changed; cleared by the next run that fills it."
        self._ddl(f"ALTER TABLE {final} ADD COLUMN IF NOT EXISTS {_qi(name)} {target} COMMENT {_literal(refilling)}")

    def _rebuild(self, schema, table, name, current, target, pk, type_change, incoming) -> dict:
        # Snowflake converts a column in place only to a wider type of the same kind (above), so a
        # rebuild always keeps the old column under another name and adds the new one, marked to
        # be refilled from a full read. Each DDL statement commits alone, so each step leaves a
        # state the next run finishes from: the old column is marked before it is renamed, and the
        # new one is added with its mark (_reconcile, _kept_for).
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
        final = self._ident(schema, table)
        kept = _kept_name(name, set(self._columns(schema, table)) | incoming, self._upper())
        why = f"{_KEPT}: the values of {name} before its type changed from {current} to {target}."
        self._ddl(f"ALTER TABLE {final} ALTER COLUMN {_qi(name)} COMMENT {_literal(why)}")
        self._ddl(f"ALTER TABLE {final} RENAME COLUMN {_qi(name)} TO {_qi(kept)}")
        self._add_refilling(final, name, target)
        return {
            "column": name,
            "change": SchemaChangeKind.KEPT_AS.value,
            "from": current,
            "to": target,
            "kept_as": kept,
        }

    def write_staging(self, staging_table: str, records: Iterator[Record]) -> None:
        # Rows go to a JSON Lines file on the worker's disk, every value text or null, so nothing is
        # typed until the merge, which converts each column to its type (as SQL Server's text
        # staging). A file is uploaded once it holds _SPOOL_BYTES, and the merge copies them all
        # into the staging table (_flush).
        if self._canceled:
            raise RuntimeError("The Snowflake write was canceled")
        info = self._stages[staging_table]
        columns: list[str] = info["columns"]
        types: dict[str, str] = info["types"]
        for record in records:
            if info["spool"] is None:
                path = os.path.join(info["dir"], f"{uuid.uuid4().hex}.jsonl")
                info["spool"] = (open(path, "w", encoding="utf-8"), path)
                info["spooled"] = 0
            info["seq"] += 1
            row = {c: _staged(c, record.data.get(c), types[c]) for c in columns}
            absent = [c for c in columns if c not in record.data]
            row["_dr_extracted_at"] = _text(record.extracted_at)
            row["_dr_operation"] = record.operation.value if record.operation is not None else None
            row["_dr_absent"] = json.dumps(absent) if absent else None
            row["_dr_seq"] = str(info["seq"])
            line = json.dumps(row) + "\n"
            info["spool"][0].write(line)
            info["spooled"] += len(line)
            if info["spooled"] >= _SPOOL_BYTES:
                self._upload(info)

    def _upload(self, info: dict) -> None:
        out, path = info["spool"]
        info["spool"] = None
        try:
            out.close()
            # The stage keeps the file's name: one of its own (a uuid), never reused.
            stage = self._ident(self._schema, info["stage"])
            self._run(f"PUT {_literal('file://' + path)} @{stage} AUTO_COMPRESS = TRUE OVERWRITE = TRUE")
            info["uploaded"] += 1
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def _discard_spool(self, info: dict) -> None:
        if info.get("spool") is not None:
            out, path = info["spool"]
            info["spool"] = None
            out.close()
            if os.path.exists(path):
                os.unlink(path)

    def _flush(self, staging_table: str) -> None:
        # Every file staged so far, uploaded and copied into the staging table in one COPY.
        if self._canceled:
            raise RuntimeError("The Snowflake write was canceled")
        info = self._stages[staging_table]
        if info["spool"] is not None:
            self._upload(info)
        if not info["uploaded"]:
            return
        columns: list[str] = info["columns"]
        own = ["_dr_extracted_at", "_dr_operation", "_dr_absent", "_dr_seq"]
        values = ", ".join(f"$1[{_literal(c)}]::VARCHAR" for c in [*columns, *own])
        # The staging columns are unquoted, so Snowflake holds them in upper case, and every
        # statement names them unquoted; the source's are quoted, as named.
        targets = ", ".join([*(_qi(c) for c in columns), *own])
        stage = self._ident(self._schema, info["stage"])
        self._run(
            f"COPY INTO {self._ident(self._schema, staging_table)} ({targets}) "
            f"FROM (SELECT {values} FROM @{stage}) FILE_FORMAT = (TYPE = JSON) PURGE = TRUE"
        )
        info["uploaded"] = 0

    # Merging -----------------------------------------------------------------------------------

    def _pairs(self, staging_table: str, final_cols: dict) -> list[tuple[str, str, str]]:
        # (staged source column, its name in the table, the table's type) for each staged column.
        info = self._stages[staging_table]
        return [(c, info["names"][c], final_cols[info["names"][c]]["type"]) for c in info["columns"]]

    def _latest(self, staging_table: str, pairs, pk, where: str = "TRUE", extra: str = "") -> None:
        # _dr_latest: one row per key, its newest event's values, every column converted to the
        # table's type, so it compares with the table's directly.
        import snowflake.connector

        staging = self._ident(self._schema, staging_table)
        # A name of the run's own: one shared by every run would shadow a table a pipeline names so.
        self._latest_ident = self._ident(self._schema, f"_dr_latest_{staging_table.removeprefix(_STAGING_PREFIX)}")
        by_name = {name: (src, sftype) for src, name, sftype in pairs}
        for name in pk:
            src, _ = by_name[name]
            if self._rows(f"SELECT 1 FROM {staging} WHERE {where} AND {_qi(src)} IS NULL LIMIT 1"):
                # `t.k = l.k` never matches NULL, so the row would be inserted again on every run.
                raise PipelineConfigError(f"A row has no value in key column {src}")
        for src, _name, sftype in pairs:
            if _base(sftype) == "VARCHAR" and _params(sftype):
                n = _params(sftype)[0]
                if self._rows(f"SELECT 1 FROM {staging} WHERE {where} AND LENGTH({_qi(src)}) > {n} LIMIT 1"):
                    raise PipelineConfigError(f"A value of column {src} is longer than the destination column's {n}.")
        keys = ", ".join(_convert(f"s.{_qi(by_name[k][0])}", by_name[k][1]) for k in pk)
        values = ", ".join(
            f"MAX_BY({_convert(f's.{_qi(src)}', sftype)}, s._dr_seq) AS {_qi(name)}" for src, name, sftype in pairs
        )
        try:
            self._run(
                f"CREATE OR REPLACE TEMPORARY TABLE {self._latest_table} AS SELECT {values}, "
                f"MAX_BY(CONVERT_TIMEZONE('UTC', TO_TIMESTAMP_TZ(s._dr_extracted_at)), s._dr_seq) AS _dr_ts, "
                f"MAX_BY(s._dr_operation, s._dr_seq) AS _dr_operation{extra} "
                f"FROM {staging} s WHERE {where} GROUP BY {keys}"
            )
        except snowflake.connector.errors.ProgrammingError:
            # Named by column, never by Snowflake's message, which carries the value.
            for src, _, sftype in pairs:
                if self._rows(
                    f"SELECT 1 FROM {staging} WHERE {where} AND {_qi(src)} IS NOT NULL "
                    f"AND {_convert(_qi(src), sftype, try_=True)} IS NULL LIMIT 1"
                ):
                    raise PipelineConfigError(
                        f"A value of column {src} doesn't fit the destination column's type, {sftype}."
                    ) from None
            raise

    @property
    def _latest_table(self) -> str:
        # Temporary, so it is this session's alone, but in the connection's schema: a session
        # has no current schema to make it in otherwise. Named by _latest.
        return self._latest_ident

    def _match(self, pk, left: str = "f", right: str = "l") -> str:
        return " AND ".join(f"{left}.{_qi(c)} = {right}.{_qi(c)}" for c in pk)

    def _differs(self, values: dict[str, str], revives: bool) -> str | None:
        # When a matched row is rewritten: a value staged for it differs from the table's, or
        # (`revives`) the row is marked deleted and the write brings it back. IS DISTINCT FROM
        # takes NULLs as equal and compares as each type stores its values (measured): text
        # exactly (case and trailing spaces), a NUMBER and a FLOAT by value (1.0 is 1.00, 0.0
        # is -0.0, NaN is NaN), a VARIANT by value ({"a": 1.0} is {"a": 1.00}), and a zoned time,
        # stored in UTC, by its instant.
        _, deleted = self._curated()
        differs = [f"f.{_qi(c)} IS DISTINCT FROM {v}" for c, v in values.items()]
        if revives:
            differs.append(f"f.{_qi(deleted)} IS NOT NULL")
        return " OR ".join(differs) or None

    def _refill(self, final: str, refill, names, pk) -> int:
        fill = [c for c in refill if c in names and c not in pk]
        if not fill:
            return 0
        sets = ", ".join(f"{_qi(c)} = COALESCE(f.{_qi(c)}, l.{_qi(c)})" for c in fill)
        gaps = " OR ".join(f"(f.{_qi(c)} IS NULL AND l.{_qi(c)} IS NOT NULL)" for c in fill)
        return self._run(
            f"UPDATE {final} f SET {sets} FROM {self._latest_table} l WHERE {self._match(pk)} AND ({gaps})"
        )

    def _clear_marks(self, schema: str, table: str, columns) -> None:
        final = self._ident(schema, table)
        now = self._columns(schema, table)
        for c in columns:
            if now.get(c, {}).get("comment", "").startswith(_REFILLING):
                self._run(f"ALTER TABLE {final} ALTER COLUMN {_qi(c)} UNSET COMMENT")

    def _count(self, sql: str) -> int:
        return int(self._rows(sql)[0][0])

    def _refuse_an_empty_snapshot(self, final: str, place: str, soft: bool) -> None:
        _, deleted = self._curated()
        live = f" WHERE {_qi(deleted)} IS NULL" if soft else ""
        existing = self._count(f"SELECT COUNT(*) FROM {final}{live}")
        if existing:
            raise RuntimeError(
                f"The source returned no rows; refusing to remove the {existing} rows "
                f"in {place}. If the source really is empty, clear the destination table yourself."
            )

    def _remove_all(self, final: str) -> int:
        return self._run(f"DELETE FROM {final}")

    def merge_to_final(
        self,
        staging_table: str,
        stream: str,
        primary_key_columns: list[str],
        write_mode: WriteMode,
        delete_strategy: DeleteStrategy,
        refill: list[str] | None = None,
    ) -> WriteResult:
        schema, table = self._schema, stream
        final = self._ident(schema, table)
        staging = self._ident(self._schema, staging_table)
        names = self._stages[staging_table]["names"]
        pk = [names.get(c, c) for c in primary_key_columns]
        ts, deleted = self._curated()
        self._flush(staging_table)
        pairs = self._pairs(staging_table, self._columns(schema, table))
        data = [name for _, name, _ in pairs]
        staged = self._count(f"SELECT COUNT(*) FROM {staging}")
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
        # DDL commits whatever transaction is open, so _dr_latest is made before the one below.
        self._latest(staging_table, pairs, pk)
        cols = ", ".join(_qi(c) for c in data)
        new_values = ", ".join(f"l.{_qi(c)}" for c in data)
        extra_cols, extra_values = self._lineage_insert()
        self._run("BEGIN")
        try:
            deleted_rows = self._remove_all(final) if write_mode == WriteMode.REPLACE else 0
            inserted = updated = 0
            if write_mode == WriteMode.MERGE:
                sets = [f"{_qi(c)} = l.{_qi(c)}" for c in data if c not in pk]
                sets.append(f"{_qi(ts)} = l._dr_ts")
                sets += [f"{_qi(n)} = {v}" for n, v, rewritten in self._lineage() if rewritten]
                soft = delete_strategy == DeleteStrategy.SOFT_DELETE
                if soft:
                    sets.append(f"{_qi(deleted)} = NULL")
                differs = self._differs({c: f"l.{_qi(c)}" for c in data if c not in pk}, revives=soft)
                matched = f" WHEN MATCHED AND ({differs}) THEN UPDATE SET {', '.join(sets)}" if differs else ""
                result = self._rows(
                    f"MERGE INTO {final} f USING {self._latest_table} l ON {self._match(pk)}{matched} "
                    f"WHEN NOT MATCHED THEN INSERT ({cols}, {_qi(ts)}{extra_cols}) VALUES ({new_values}, l._dr_ts{extra_values})"
                )
                inserted = int(result[0][0])
                updated = int(result[0][1]) if differs else 0
            else:
                # APPEND and REPLACE insert only keys the table lacks. A MERGE, never INSERT ... WHERE
                # NOT EXISTS: a MERGE waits for another session's on the table and then sees its rows,
                # where two such INSERTs both add a key (measured), and no constraint refuses it.
                result = self._rows(
                    f"MERGE INTO {final} f USING {self._latest_table} l ON {self._match(pk)} "
                    f"WHEN NOT MATCHED THEN INSERT ({cols}, {_qi(ts)}{extra_cols}) VALUES ({new_values}, l._dr_ts{extra_values})"
                )
                inserted = int(result[0][0])
            if refill:
                updated += self._refill(final, refill, data, pk)
            if delete_strategy == DeleteStrategy.HARD_DELETE:
                deleted_rows += self._run(
                    f"DELETE FROM {final} f WHERE NOT EXISTS (SELECT 1 FROM {self._latest_table} l WHERE {self._match(pk)})"
                )
            elif delete_strategy == DeleteStrategy.SOFT_DELETE:
                # Guarded on IS NULL, so a row keeps the time it was first seen missing.
                deleted_rows += self._run(
                    f"UPDATE {final} f SET {_qi(deleted)} = CURRENT_TIMESTAMP() WHERE f.{_qi(deleted)} IS NULL "
                    f"AND NOT EXISTS (SELECT 1 FROM {self._latest_table} l WHERE {self._match(pk)})"
                )
            self._commit()
        except BaseException:
            if self._conn is not None:
                self._run("ROLLBACK")
            raise
        if refill:
            self._clear_marks(schema, table, refill)
        written = inserted + updated
        return WriteResult(
            records_written=written,
            records_skipped=staged - written,
            records_inserted=inserted,
            records_updated=updated,
            records_deleted=deleted_rows,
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
        schema, table = self._schema, stream
        final = self._ident(schema, table)
        staging = self._ident(self._schema, staging_table)
        names = self._stages[staging_table]["names"]
        pk = [names.get(c, c) for c in primary_key_columns]
        ts, deleted_col = self._curated()
        soft = delete_strategy == DeleteStrategy.SOFT_DELETE
        self._flush(staging_table)
        pairs = self._pairs(staging_table, self._columns(schema, table))
        data = [name for _, name, _ in pairs]
        update_cols = [c for c in data if c not in pk]
        source_of = {name: src for src, name, _ in pairs}
        if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
            snapshot = self._count(
                f"SELECT COUNT(*) FROM {staging} WHERE _dr_operation IS NULL OR _dr_operation NOT IN ('DELETE', 'TRUNCATE')"
            )
            if snapshot == 0:
                self._refuse_an_empty_snapshot(final, f"{schema}.{table}", soft=soft)
        staged = self._count(f"SELECT COUNT(*) FROM {staging}")
        conditions = ["(_dr_operation IS NULL OR _dr_operation <> 'TRUNCATE')"]
        truncated_at = None
        if delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
            # A source TRUNCATE empties the table at that point in the stream: what came after the
            # last one is applied (SOFT_DELETE marks the rest instead, below).
            truncated_at = self._rows(f"SELECT MAX(_dr_seq) FROM {staging} WHERE _dr_operation = 'TRUNCATE'")[0][0]
            if truncated_at is not None:
                conditions.append(f"_dr_seq > {int(truncated_at)}")
        else:
            conditions.append("(_dr_operation IS NULL OR _dr_operation <> 'DELETE')")
        where = " AND ".join(conditions)

        # A column some event left out takes the newest value an event of the batch sent for its
        # key, else the table's current value, as on Postgres.
        omitted = sorted(
            {
                row[0]
                for row in self._rows(
                    f"SELECT DISTINCT a.value::VARCHAR FROM {staging} s, LATERAL FLATTEN(INPUT => PARSE_JSON(s._dr_absent)) a "
                    f"WHERE s._dr_absent IS NOT NULL AND (s._dr_operation IS NULL OR s._dr_operation NOT IN ('DELETE', 'TRUNCATE'))"
                )
            }
            & {source_of[c] for c in update_cols}
        )
        by_source = {src: (name, sftype) for src, name, sftype in pairs}
        extra = ""
        sent_flags: dict[str, tuple[str, str]] = {}
        for i, src in enumerate(omitted):
            name, sftype = by_source[src]
            sent = f"(s._dr_absent IS NULL OR NOT ARRAY_CONTAINS({_literal(src)}::VARIANT, PARSE_JSON(s._dr_absent)))"
            sent_order = f"IFF({sent} AND (s._dr_operation IS NULL OR s._dr_operation <> 'DELETE'), s._dr_seq, NULL)"
            extra += (
                f", MAX_BY({_convert(f's.{_qi(src)}', sftype)}, {sent_order}) AS {_qi(f'_dr_value_{i}')}"
                f", COUNT({sent_order}) > 0 AS {_qi(f'_dr_sent_{i}')}"
            )
            sent_flags[name] = (f"_dr_value_{i}", f"_dr_sent_{i}")
        self._latest(staging_table, pairs, pk, where, extra)

        def value(c: str, current: str) -> str:
            if c not in sent_flags:
                return f"l.{_qi(c)}"
            val, flag = sent_flags[c]
            return f"IFF(l.{_qi(flag)}, l.{_qi(val)}, {current})"

        live = "(l._dr_operation IS NULL OR l._dr_operation <> 'DELETE')"
        cols = ", ".join(_qi(c) for c in data)
        self._run("BEGIN")
        try:
            deleted = removed = 0
            if truncated_at is not None and not soft:
                deleted += self._remove_all(final)
            if delete_strategy == DeleteStrategy.HARD_DELETE:
                removed = self._run(
                    f"DELETE FROM {final} f USING {self._latest_table} l WHERE l._dr_operation = 'DELETE' AND {self._match(pk)}"
                )
            elif soft:
                # A key the table doesn't have is left alone, as on Postgres.
                removed = self._run(
                    f"UPDATE {final} f SET {_qi(deleted_col)} = CURRENT_TIMESTAMP() FROM {self._latest_table} l "
                    f"WHERE f.{_qi(deleted_col)} IS NULL AND l._dr_operation = 'DELETE' AND {self._match(pk)}"
                )
            deleted += removed
            sets = [f"{_qi(c)} = {value(c, f'f.{_qi(c)}')}" for c in update_cols]
            sets.append(f"{_qi(ts)} = l._dr_ts")
            sets += [f"{_qi(n)} = {v}" for n, v, rewritten in self._lineage() if rewritten]
            extra_cols, extra_values = self._lineage_insert()
            if soft:
                sets.append(f"{_qi(deleted_col)} = NULL")
            differs = self._differs({c: value(c, f"f.{_qi(c)}") for c in update_cols}, revives=soft)
            updated = (
                self._run(
                    f"UPDATE {final} f SET {', '.join(sets)} FROM {self._latest_table} l "
                    f"WHERE {self._match(pk)} AND {live} AND ({differs})"
                )
                if differs
                else 0
            )
            # A MERGE, as merge_to_final's inserts are.
            result = self._rows(
                f"MERGE INTO {final} f USING (SELECT * FROM {self._latest_table} "
                f"WHERE _dr_operation IS NULL OR _dr_operation <> 'DELETE') l "
                f"ON {self._match(pk)} WHEN NOT MATCHED THEN INSERT ({cols}, {_qi(ts)}{extra_cols}) "
                f"VALUES ({', '.join(value(c, 'NULL') for c in data)}, l._dr_ts{extra_values})"
            )
            inserted = int(result[0][0])
            if soft and truncated_at is not None:
                # SOFT_DELETE's truncate: every live row no change after it touched.
                deleted += self._run(
                    f"UPDATE {final} f SET {_qi(deleted_col)} = CURRENT_TIMESTAMP() WHERE f.{_qi(deleted_col)} IS NULL "
                    f"AND NOT EXISTS (SELECT 1 FROM {self._latest_table} l WHERE {self._match(pk)})"
                )
            if full_snapshot and delete_strategy in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE):
                # Staging holds the whole table plus every change since: a key absent from it was
                # deleted before the snapshot.
                keys = " AND ".join(
                    f"{_convert(f's.{_qi(source_of[c])}', by_source[source_of[c]][1])} = f.{_qi(c)}" for c in pk
                )
                absent = (
                    f"NOT EXISTS (SELECT 1 FROM {staging} s WHERE (s._dr_operation IS NULL OR "
                    f"s._dr_operation <> 'TRUNCATE') AND {keys})"
                )
                deleted += self._run(
                    f"UPDATE {final} f SET {_qi(deleted_col)} = CURRENT_TIMESTAMP() WHERE f.{_qi(deleted_col)} IS NULL AND {absent}"
                    if soft
                    else f"DELETE FROM {final} f WHERE {absent}"
                )
            if full_snapshot and refill:
                updated += self._refill(final, refill, data, pk)
            self._commit()
        except BaseException:
            if self._conn is not None:
                self._run("ROLLBACK")
            raise
        if full_snapshot and refill:
            self._clear_marks(schema, table, refill)
        return WriteResult(
            records_written=inserted + updated,
            records_skipped=max(0, staged - inserted - updated - removed),
            records_inserted=inserted,
            records_updated=updated,
            records_deleted=deleted,
        )

    # Cleanup -----------------------------------------------------------------------------------

    def cleanup_stale_staging_tables(self, active_pipeline_ids: list[str]) -> int:
        # Staging in Snowflake is temporary, gone with a dead run's session; what one left on this
        # host's disk is removed unless its run still holds it (local_staging.remove_stale).
        return local_staging.remove_stale(_SPOOL_ROOT, active_pipeline_ids, {i["dir"] for i in self._stages.values()})

    def drop_staging_table(self, staging_table: str) -> None:
        # Only what this session made: another session's temporary objects went with it, and a
        # table of that name another session sees is a permanent one, never this run's.
        info = self._stages.pop(staging_table, None)
        if info is None:
            return
        self._discard_spool(info)
        local_staging.release(info["dir"], info["lock"])
        self._run(f"DROP TABLE IF EXISTS {self._ident(self._schema, staging_table)}")
        self._run(f"DROP STAGE IF EXISTS {self._ident(self._schema, info['stage'])}")

    def drop_final_table(self, stream: str) -> None:
        self._run(f"DROP TABLE IF EXISTS {self._ident(self._schema, stream)}")
