# Copies one fixed table from a source to a destination through the engine's own run
# (RunExecutor and the registered connectors, on a throwaway SQLite control plane), times each
# run, then compares every row and value of what landed with the source, read with the databases'
# drivers, pyarrow and deltalake, and none of Ferryman's connectors. A source or destination is a
# database, a folder of Parquet files or a Delta table, the last two in a container of Azure Blob
# Storage. The guide's Benchmark page says how to run it.
import argparse
import hashlib
import io
import json
import multiprocessing
import os
import platform
import resource
import ssl
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

import ferryman
import ferryman.db.models  # noqa: F401
from ferryman.connectors.registry import get_registry
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.db.models.tenant import Tenant
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker.executor import RunExecutor

SOURCES = ("postgres", "sqlserver", "mysql", "parquet")
DESTINATIONS = ("postgres", "sqlserver", "delta")
# A folder of Parquet files and a Delta table are both in a container of Azure Blob Storage.
STORED = ("parquet", "delta")
CONNECTORS = {
    "postgres": "postgres",
    "sqlserver": "azuresql",
    "mysql": "mysql",
    "parquet": "azureblob",
    "delta": "azureblob",
}
IMAGES = {
    "postgres": "postgres:16-alpine",
    "sqlserver": "mcr.microsoft.com/mssql/server:2022-latest",
    "mysql": "mysql:8.4",
    "storage": "mcr.microsoft.com/azure-storage/azurite:3.37.0",
}
SOURCE_NAMESPACE = "ferryman_bench_src"
DESTINATION_NAMESPACE = "ferryman_bench_dst"
TABLE = "orders"
FULL = "orders_full"
INCREMENTAL = "orders_incremental"
CHANGES = "orders_changes"
TARGETS = (FULL, INCREMENTAL, CHANGES)
# The sources whose change read needs nothing the stock image lacks. PostgreSQL's needs wal2json.
CHANGE_READS = {"sqlserver": ReadStrategy.CHANGE_TRACKING, "mysql": ReadStrategy.CDC}
_FILE_ROWS = 100_000
# The storage emulators this process started, by account: where each answers and its key.
_EMULATED: dict[str, dict] = {}
_PASSWORD = "Ferryman!Bench123"
# getrusage counts in kilobytes on Linux and in bytes on macOS.
_MAXRSS_PER_MB = 1024 * 1024 if sys.platform == "darwin" else 1024
_LOAD_ROWS = 20_000
_FETCH_ROWS = 20_000


@dataclass(frozen=True)
class Column:
    name: str
    # How its values are compared, whatever type each database holds them as.
    kind: str
    postgres: str
    sqlserver: str
    mysql: str


COLUMNS = (
    Column("id", "whole", "bigint NOT NULL", "bigint NOT NULL", "bigint NOT NULL"),
    Column("customer_id", "whole", "integer NOT NULL", "int NOT NULL", "int NOT NULL"),
    Column("status", "text", "character varying(16) NOT NULL", "nvarchar(16) NOT NULL", "varchar(16) NOT NULL"),
    Column("email", "text", "character varying(120) NOT NULL", "nvarchar(120) NOT NULL", "varchar(120) NOT NULL"),
    Column("customer_name", "text", "text NOT NULL", "nvarchar(200) NOT NULL", "varchar(200) NOT NULL"),
    Column("amount", "decimal", "numeric(12,2) NOT NULL", "decimal(12,2) NOT NULL", "decimal(12,2) NOT NULL"),
    Column("quantity", "whole", "integer NOT NULL", "int NOT NULL", "int NOT NULL"),
    Column("discount", "float", "double precision", "float", "double"),
    Column("is_gift", "flag", "boolean NOT NULL", "bit NOT NULL", "tinyint(1) NOT NULL"),
    Column(
        "created_at", "instant", "timestamp with time zone NOT NULL", "datetimeoffset(6) NOT NULL", "timestamp(6) NULL"
    ),
    Column(
        "updated_at", "moment", "timestamp without time zone NOT NULL", "datetime2(6) NOT NULL", "datetime(6) NOT NULL"
    ),
    Column("ship_date", "date", "date", "date", "date"),
    Column("reference", "uuid", "uuid NOT NULL", "uniqueidentifier NOT NULL", "char(36) NOT NULL"),
    Column("note", "text", "text", "nvarchar(max)", "text"),
)
NAMES = [c.name for c in COLUMNS]

_STATUSES = ("new", "paid", "packed", "shipped", "delivered", "canceled")
_PEOPLE = ("Ana", "Zoë", "José", "Łukasz", "Siobhán", "李雷", "Aiko", "Noor", "Dmitri", "Oluwaseun", "Anaïs", "Tom")
_FAMILIES = ("O'Brien", "García", "Müller", "Nguyễn", "Smith", "Østergaard", "Kowalski", "王", "Haddad", "D'Souza")
_WORDS = ("leave", "at", "the", "door", "fragile", "gift", "call", "before", "délai", "größe", "📦", "back", "gate")
# Values a careless copy changes: an empty text, text that reads as NULL, quotes and separators,
# line breaks, a backslash and a space at either end.
_AWKWARD = ("", "NULL", "\\N", 'say "hi", then go', "two\nlines", "tab\there", "back\\slash", " padded ", "'")
_EPOCH = datetime(2021, 1, 1, tzinfo=timezone.utc)
_CHANGED_AT = datetime(2026, 6, 1)
_GOLDEN = 0x9E3779B97F4A7C15F39CC0605CEDC835


def row(i: int, changed_at: datetime | None = None) -> tuple:
    # Row i is the same on every machine: each value is arithmetic on its id, never a random draw.
    h = (i * 2654435761) % 4294967296
    g = (i * 40503 + 12345) % 65521
    created = _EPOCH + timedelta(seconds=h % 126_000_000, microseconds=(h * 7 + g) % 1_000_000)
    updated = created.replace(tzinfo=None) + timedelta(seconds=g)
    if changed_at is not None:
        updated = changed_at + timedelta(microseconds=i % 1_000_000)
    if i % 4 == 0:
        note = None
    elif i % 53 == 0:
        note = _AWKWARD[g % len(_AWKWARD)]
    else:
        note = " ".join(_WORDS[(h >> k) % len(_WORDS)] for k in range(1 + g % 24))
    cents = h % 100_000_000
    return (
        i,
        1 + h % 250_000,
        _STATUSES[g % len(_STATUSES)],
        f"user{h % 250_000}.{g}@example.com",
        f"{_PEOPLE[h % len(_PEOPLE)]} {_FAMILIES[g % len(_FAMILIES)]}",
        Decimal(-cents if i % 50 == 7 else cents).scaleb(-2),
        1 + g % 12,
        None if i % 10 == 3 else (h % 10007) / 10007,
        g % 9 == 0,
        created,
        updated,
        None if i % 5 == 0 else date(2021, 1, 1) + timedelta(days=h % 1800),
        str(uuid.UUID(int=(i * _GOLDEN) % (1 << 128))),
        note,
    )


def _quoted(db: str, name: str) -> str:
    match db:
        case "postgres":
            return f'"{name}"'
        case "sqlserver":
            return f"[{name}]"
        case "mysql":
            return f"`{name}`"
        case _:
            raise ValueError(db)


def _place(db: str, namespace: str, table: str) -> str:
    return f"{_quoted(db, namespace)}.{_quoted(db, table)}"


def _mysql_tls(mode: str) -> dict:
    # The connection's own `sslmode`, as the MySQL source reads it: these connections carry the
    # same rows and the same password.
    match mode:
        case "disabled":
            return {"ssl_disabled": True}
        case "preferred":
            return {}
        case "required" | "verify-ca" | "verify-identity":
            context = ssl.create_default_context()
            context.check_hostname = mode == "verify-identity"
            context.verify_mode = ssl.CERT_NONE if mode == "required" else ssl.CERT_REQUIRED
            return {"ssl": context}
        case _:
            raise ValueError(mode)


def _connect(db: str, settings: dict) -> Any:
    match db:
        case "postgres":
            import psycopg2

            keys = ("host", "port", "dbname", "user", "password", "sslmode")
            conn = psycopg2.connect(
                **{k: settings[k] for k in keys if k in settings}, options="-c TimeZone=UTC -c DateStyle=ISO"
            )
        case "sqlserver":
            from ferryman.connectors import sqlserver

            conn = sqlserver.open_connection(settings, None)
        case "mysql":
            import pymysql

            conn = pymysql.connect(
                host=settings["host"],
                port=int(settings.get("port", 3306)),
                user=settings["user"],
                password=settings.get("password", ""),
                charset="utf8mb4",
                init_command="SET time_zone = '+00:00'",
                **_mysql_tls(settings.get("sslmode") or "preferred"),
            )
        case _:
            raise ValueError(db)
    conn.autocommit = False
    return conn


def _run(conn: Any, *statements: str) -> None:
    with closing(conn.cursor()) as cur:
        for statement in statements:
            cur.execute(statement)
    conn.commit()


def _container(settings: dict) -> Any:
    from azure.storage.blob import BlobServiceClient, ContainerClient

    emulated = _EMULATED.get(settings["account"])
    if emulated:
        service = BlobServiceClient.from_connection_string(emulated["connection"], api_version="2023-11-03")
        return service.get_container_client(settings["container"])
    url = f"https://{settings['account']}.blob.core.windows.net"
    return ContainerClient(url, settings["container"], credential=settings["sas_token"])


def _delta_options(settings: dict) -> dict:
    emulated = _EMULATED.get(settings["account"])
    if emulated:
        return {
            "account_name": settings["account"],
            "account_key": emulated["key"],
            "azure_storage_endpoint": emulated["endpoint"],
            "allow_http": "true",
        }
    return {"account_name": settings["account"], "sas_token": settings["sas_token"]}


def _folders(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(f"{name}/" for name in names)


def check_namespace(db: str, settings: dict, namespace: str, tables: tuple[str, ...]) -> None:
    # A run's housekeeping drops staging tables no pipeline of its control plane owns, and this
    # control plane knows only the benchmark's: so nothing else may be here before one starts.
    if db in STORED:
        # A container has no namespaces: the benchmark's folders are its whole place there.
        own = _folders((TABLE, *TARGETS))
        with _container(settings) as container:
            others = [name for name in container.list_blob_names() if not name.startswith(own)][:5]
        if others:
            raise SystemExit(
                f"The container {settings['container']} holds files that are not the benchmark's "
                f"({', '.join(others)}): it runs only in a container of its own. Move or delete them first."
            )
        return
    with closing(_connect(db, settings)) as conn, closing(conn.cursor()) as cur:
        cur.execute(f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{namespace}'")
        others = sorted({str(name) for (name,) in cur.fetchall()} - set(tables))
    if others:
        raise SystemExit(
            f"{namespace} holds tables that are not the benchmark's ({', '.join(others[:5])}): "
            "it runs only in a namespace of its own. Move or drop them first."
        )


def make_namespace(db: str, settings: dict, namespace: str, tables: tuple[str, ...]) -> None:
    # Only ever these tables, dropped with no CASCADE: a server someone points the benchmark at
    # loses nothing else. A foreign key of theirs onto one stops the drop, and so does a view on
    # PostgreSQL; SQL Server and MySQL drop a table a view reads, and the view reads the next one.
    if db in STORED:
        with _container(settings) as container:
            for folder in _folders(tables):
                for name in list(container.list_blob_names(name_starts_with=folder)):
                    container.delete_blob(name)
        return
    drops = [f"DROP TABLE IF EXISTS {_place(db, namespace, t)}" for t in tables]
    with closing(_connect(db, settings)) as conn:
        match db:
            case "postgres":
                _run(conn, f'CREATE SCHEMA IF NOT EXISTS "{namespace}"', *drops)
            case "sqlserver":
                _run(conn, f"IF SCHEMA_ID('{namespace}') IS NULL EXEC('CREATE SCHEMA [{namespace}]')", *drops)
            case "mysql":
                _run(conn, f"CREATE DATABASE IF NOT EXISTS `{namespace}` CHARACTER SET utf8mb4", *drops)
            case _:
                raise ValueError(db)


def create_source_table(db: str, settings: dict, changes: bool = False) -> None:
    if db == "parquet":
        return
    columns = ", ".join(f"{_quoted(db, c.name)} {getattr(c, db)}" for c in COLUMNS)
    place = _place(db, SOURCE_NAMESPACE, TABLE)
    index = f"CREATE INDEX orders_updated_at ON {place} ({_quoted(db, 'updated_at')})"
    with closing(_connect(db, settings)) as conn:
        # Whatever the database's default: the names and notes need four-byte characters.
        stored = " DEFAULT CHARSET = utf8mb4" if db == "mysql" else ""
        _run(conn, f"CREATE TABLE {place} ({columns}, PRIMARY KEY ({_quoted(db, 'id')})){stored}", index)
        if changes and db == "sqlserver":
            _run(conn, f"ALTER TABLE {place} ENABLE CHANGE_TRACKING")


def _copy_text(value: object) -> str:
    if value is None:
        return "\\N"
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, str):
        return value.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    return repr(value) if isinstance(value, float) else str(value)


def _as_parameters(db: str, values: tuple) -> tuple:
    # An instant goes to SQL Server as text with its offset, which pyodbc can't bind, and to
    # MySQL as the session's time, which is UTC.
    created = values[9]
    return (*values[:9], created.isoformat() if db == "sqlserver" else created.replace(tzinfo=None), *values[10:])


def load(db: str, settings: dict, ids: range, changed_at: datetime | None = None) -> None:
    # In a process of its own: the rows it makes never count in the memory a run is said to take.
    making = multiprocessing.get_context("spawn").Process(target=_load, args=(db, settings, ids, changed_at, _EMULATED))
    making.start()
    making.join()
    if making.exitcode:
        raise SystemExit(f"Loading the source table failed (exit {making.exitcode})")


def _load_files(settings: dict, ids: range, changed_at: datetime | None) -> None:
    # One file for every _FILE_ROWS rows, named by its first id: names are in id order.
    import pyarrow as pa
    import pyarrow.parquet as pq

    # The types the databases' columns have, every column named: a file whose rows all have no
    # value in one would otherwise say that column has no type, and the folder's columns change.
    kinds = {"text": pa.string(), "uuid": pa.string(), "float": pa.float64(), "flag": pa.bool_()}
    types = {
        **{c.name: kinds[c.kind] for c in COLUMNS if c.kind in kinds},
        "id": pa.int64(),
        "customer_id": pa.int32(),
        "quantity": pa.int32(),
        "amount": pa.decimal128(12, 2),
        "created_at": pa.timestamp("us", "UTC"),
        "updated_at": pa.timestamp("us"),
        "ship_date": pa.date32(),
    }
    untyped = [name for name in NAMES if name not in types]
    if untyped:
        raise SystemExit(f"The benchmark's Parquet files have no type for {', '.join(untyped)}")
    with _container(settings) as container:
        for start in range(ids.start, ids.stop, _FILE_ROWS):
            rows = [row(i, changed_at) for i in range(start, min(start + _FILE_ROWS, ids.stop))]
            arrays = {name: pa.array(values, type=types.get(name)) for name, values in zip(NAMES, zip(*rows))}
            body = io.BytesIO()
            pq.write_table(pa.table(arrays), body)
            container.upload_blob(f"{TABLE}/part-{start:012d}.parquet", body.getvalue(), overwrite=True)


def _load(db: str, settings: dict, ids: range, changed_at: datetime | None, emulated: dict) -> None:
    _EMULATED.update(emulated)
    if db == "parquet":
        _load_files(settings, ids, changed_at)
        return
    place = _place(db, SOURCE_NAMESPACE, TABLE)
    names = ", ".join(_quoted(db, n) for n in NAMES)
    with closing(_connect(db, settings)) as conn, closing(conn.cursor()) as cur:
        if db == "sqlserver":
            cur.fast_executemany = True
        for start in range(ids.start, ids.stop, _LOAD_ROWS):
            rows = [row(i, changed_at) for i in range(start, min(start + _LOAD_ROWS, ids.stop))]
            match db:
                case "postgres":
                    text = "".join("\t".join(_copy_text(v) for v in r) + "\n" for r in rows)
                    cur.copy_expert(f"COPY {place} ({names}) FROM STDIN", io.StringIO(text))
                case "sqlserver":
                    marks = ", ".join("CAST(? AS nvarchar(40))" if c.kind == "instant" else "?" for c in COLUMNS)
                    cur.executemany(
                        f"INSERT INTO {place} ({names}) VALUES ({marks})", [_as_parameters(db, r) for r in rows]
                    )
                case "mysql":
                    marks = ", ".join(["%s"] * len(COLUMNS))
                    cur.executemany(
                        f"INSERT INTO {place} ({names}) VALUES ({marks})", [_as_parameters(db, r) for r in rows]
                    )
                case _:
                    raise ValueError(db)
            conn.commit()


def change(db: str, settings: dict, rows: int, round_: int) -> int:
    # A hundredth of the rows changed where they stand, and as many new ones after the last.
    # A folder's files are never rewritten: there only the new rows, in a new file.
    at = _CHANGED_AT + timedelta(days=round_)
    new = max(rows // 100, 1)
    first = rows + 1 + (round_ - 1) * new
    if db == "parquet":
        load(db, settings, range(first, first + new), at)
        return new
    place = _place(db, SOURCE_NAMESPACE, TABLE)
    q = lambda name: _quoted(db, name)  # noqa: E731
    with closing(_connect(db, settings)) as conn, closing(conn.cursor()) as cur:
        cur.execute(
            f"UPDATE {place} SET {q('status')} = 'returned', {q('quantity')} = {q('quantity')} + 1, "
            f"{q('amount')} = {q('amount')} + 1.25, {q('note')} = 'returned in round {round_}', "
            f"{q('updated_at')} = '{at.isoformat(sep=' ')}' WHERE {q('id')} % 100 = {round_ * 7 % 100} "
            f"AND {q('id')} <= {rows}"
        )
        changed = cur.rowcount
        conn.commit()
    load(db, settings, range(first, first + new), at)
    return changed + new


def _selected(db: str, column: Column) -> str:
    name = _quoted(db, column.name)
    # pyodbc reads no datetimeoffset by itself: the instant is read as its UTC time.
    if db == "sqlserver" and column.kind == "instant":
        return f"CAST(SWITCHOFFSET({name}, '+00:00') AS datetime2(6))"
    return name


def _plain(kind: str, value: object) -> object:
    if value is None:
        return None
    match kind:
        case "whole" | "flag":
            return int(value)  # type: ignore[call-overload]
        case "decimal":
            return format(Decimal(str(value)).normalize(), "f")
        case "float":
            return float(value)  # type: ignore[arg-type]
        case "text":
            return str(value)
        case "uuid":
            return str(value).lower()
        case "instant":
            assert isinstance(value, datetime)
            return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
        case "moment" | "date":
            return value
        case _:
            raise ValueError(kind)


def _read_files(settings: dict) -> Iterator[tuple]:
    import pyarrow.parquet as pq

    kinds = [c.kind for c in COLUMNS]
    with _container(settings) as container:
        for name in sorted(container.list_blob_names(name_starts_with=f"{TABLE}/")):
            held = pq.read_table(io.BytesIO(container.download_blob(name).readall()), columns=NAMES)
            for values in zip(*(held.column(n).to_pylist() for n in NAMES)):
                yield tuple(_plain(kind, value) for kind, value in zip(kinds, values))


def _read_delta(settings: dict, table: str) -> Iterator[tuple]:
    # The whole table in memory, sorted there: a Delta table has no order of its own.
    import pyarrow.compute as pc
    from deltalake import DeltaTable

    kinds = [c.kind for c in COLUMNS]
    place = f"az://{settings['container']}/{table}"
    held = DeltaTable(place, storage_options=_delta_options(settings)).to_pyarrow_table(columns=NAMES)
    held = held.take(pc.sort_indices(held, sort_keys=[("id", "ascending")]))
    for batch in held.to_batches(max_chunksize=_FETCH_ROWS):
        for values in zip(*(batch.column(n).to_pylist() for n in NAMES)):
            yield tuple(_plain(kind, value) for kind, value in zip(kinds, values))


def read(db: str, settings: dict, namespace: str, table: str) -> Iterator[tuple]:
    # Every row in key order, each value as the kind its column holds.
    if db == "parquet":
        yield from _read_files(settings)
        return
    if db == "delta":
        yield from _read_delta(settings, table)
        return
    columns = ", ".join(_selected(db, c) for c in COLUMNS)
    query = f"SELECT {columns} FROM {_place(db, namespace, table)} ORDER BY {_quoted(db, 'id')}"
    kinds = [c.kind for c in COLUMNS]
    with closing(_connect(db, settings)) as conn:
        match db:
            case "postgres":
                cur = conn.cursor(name="ferryman_benchmark")
                cur.itersize = _FETCH_ROWS
            case "mysql":
                import pymysql.cursors

                cur = conn.cursor(pymysql.cursors.SSCursor)
            case _:
                cur = conn.cursor()
        with closing(cur):
            cur.execute(query)
            while rows := cur.fetchmany(_FETCH_ROWS):
                for values in rows:
                    yield tuple(_plain(kind, value) for kind, value in zip(kinds, values))


@dataclass
class Check:
    table: str
    source_rows: int = 0
    target_rows: int = 0
    missing: int = 0
    unexpected: int = 0
    different: int = 0
    examples: list[str] = field(default_factory=list)
    fingerprint: str = ""

    @property
    def matches(self) -> bool:
        return not (self.missing or self.unexpected or self.different) and self.source_rows == self.target_rows

    def _note(self, example: str) -> None:
        if len(self.examples) < 5:
            self.examples.append(example)


def compare(source: Iterator[tuple], target: Iterator[tuple], table: str) -> Check:
    # Both in key order. A key the target holds twice is counted as unexpected the second time.
    check = Check(table)
    digest = hashlib.sha256()
    theirs = next(target, None)
    for ours in source:
        check.source_rows += 1
        digest.update(repr(ours).encode())
        while theirs is not None and theirs[0] < ours[0]:
            check.unexpected += 1
            check.target_rows += 1
            check._note(f"id {theirs[0]} is in the target and not in the source")
            theirs = next(target, None)
        if theirs is None or theirs[0] != ours[0]:
            check.missing += 1
            check._note(f"id {ours[0]} is missing from the target")
            continue
        if theirs != ours:
            check.different += 1
            wrong = [n for n, a, b in zip(NAMES, ours, theirs) if a != b]
            check._note(f"id {ours[0]} differs in {', '.join(wrong)}")
        check.target_rows += 1
        theirs = next(target, None)
    while theirs is not None:
        check.unexpected += 1
        check.target_rows += 1
        check._note(f"id {theirs[0]} is in the target and not in the source")
        theirs = next(target, None)
    check.fingerprint = digest.hexdigest()
    return check


@dataclass
class Timed:
    name: str
    rows_read: int
    rows_inserted: int | None
    rows_updated: int | None
    seconds: float
    read_and_stage_seconds: float | None
    merge_seconds: float | None
    rows_per_second: int
    peak_memory_mb: int


class Runs:
    def __init__(self, directory: str, source: tuple[str, dict], destination: tuple[str, dict]) -> None:
        url = f"sqlite:///{directory}/control-plane.db"
        # Every PostgreSQL connector asks the control plane named here whether it is the server
        # just connected to (pg_server.check_server); unset, it names a PostgreSQL on localhost.
        os.environ["FERRYMAN_DB_URL"] = url
        engine = sa.create_engine(url)
        Base.metadata.create_all(engine)
        self._session = Session(engine)
        self._tenant = Tenant(id=uuid.uuid4(), name="benchmark")
        self._session.add(self._tenant)
        self._session.flush()
        self._source_db = source[0]
        self._source = self._connection(source, SOURCE_NAMESPACE, is_source=True)
        self._destination = self._connection(destination, DESTINATION_NAMESPACE, is_destination=True)
        self._session.commit()

    def _connection(self, place: tuple[str, dict], namespace: str, **role: bool) -> Connection:
        db, settings = place
        if db in STORED:
            config = dict(settings)
        else:
            key = get_registry().source_type(CONNECTORS[db]).namespace_key if "is_source" in role else "schema"
            config = {**settings, key: namespace}
        connection = Connection(
            id=uuid.uuid4(),
            tenant_id=self._tenant.id,
            name=f"{db} {namespace}",
            connector=CONNECTORS[db],
            config=config,
            **role,
        )
        self._session.add(connection)
        self._session.flush()
        return connection

    def pipeline(self, table: str, strategy: ReadStrategy) -> Pipeline:
        files = self._source_db == "parquet"
        read: dict = {"options": {"file_format": "parquet"}} if files else {}
        if strategy is ReadStrategy.INCREMENTAL:
            # A folder is followed by when its files were written, a table by its own column.
            read["cursor_column"] = "_file_modified_at" if files else "updated_at"
        pipeline = Pipeline(
            id=uuid.uuid4(),
            tenant_id=self._tenant.id,
            name=table,
            source_config_id=self._source.id,
            destination_config_id=self._destination.id,
            stream=TABLE,
            read_strategy=strategy,
            read_config=read or None,
            target_config={"table": table},
            primary_key_columns=["id"],
            write_mode=WriteMode.MERGE,
            delete_strategy=DeleteStrategy.IGNORE,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
        )
        self._session.add(pipeline)
        self._session.commit()
        return pipeline

    def run(self, pipeline: Pipeline, name: str) -> Timed:
        # A run as a worker hands one to its executor: claimed, with the claim's row.
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=pipeline.tenant_id,
            pipeline_id=pipeline.id,
            status=RunStatus.CLAIMED,
            claim_token=uuid.uuid4(),
            queued_at=datetime.now(timezone.utc),
            worker_id="benchmark",
        )
        self._session.add(run)
        self._session.commit()
        self._session.add(RunClaim(run_id=run.id, worker_id="benchmark"))
        self._session.commit()
        began = time.perf_counter()
        RunExecutor(session=self._session, registry=get_registry(), worker_id="benchmark").execute(run.id)
        seconds = time.perf_counter() - began
        self._session.refresh(run)
        if run.status is not RunStatus.SUCCEEDED:
            raise SystemExit(f"{name}: the run ended {run.status.value}: {run.error_message}")
        staged = run.staged_at and run.started_at and (run.staged_at - run.started_at).total_seconds()
        merged = run.completed_at and run.staged_at and (run.completed_at - run.staged_at).total_seconds()
        return Timed(
            name=name,
            rows_read=run.records_extracted,
            rows_inserted=run.records_inserted,
            rows_updated=run.records_updated,
            seconds=round(seconds, 2),
            read_and_stage_seconds=None if staged is None else round(staged, 2),
            merge_seconds=None if merged is None else round(merged, 2),
            rows_per_second=round(run.records_extracted / seconds),
            peak_memory_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // _MAXRSS_PER_MB,
        )

    def close(self) -> None:
        self._session.close()


def _answering(connect: Callable[[], Any], seconds: int = 180) -> None:
    deadline = time.monotonic() + seconds
    while True:
        try:
            connect().close()
            return
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


@contextmanager
def storage() -> Iterator[dict]:
    # A storage account of the benchmark's own: Azurite, the Blob service's emulator. The
    # connectors reach only Azure's own hosts, by design, so for the emulator alone their
    # endpoint check, their connection pool and delta-rs's location are pointed at it here, as
    # the engine's tests do. A real account, given as settings, is reached with nothing changed.
    from unittest import mock

    import urllib3
    from azure.storage.blob import BlobServiceClient, ContainerSasPermissions, generate_container_sas
    from testcontainers.azurite import AzuriteContainer

    from ferryman.connectors import object_store
    from ferryman.connectors.destinations import azure_blob as blob_destination
    from ferryman.connectors.endpoints import Endpoint
    from ferryman.connectors.sources import azure_blob as blob_source

    with ExitStack() as stack:
        emulator = stack.enter_context(AzuriteContainer(IMAGES["storage"]))
        account, key = emulator.account_name, emulator.account_key
        host, port = emulator.get_container_host_ip(), int(emulator.get_exposed_port(10000))
        connection = emulator.get_connection_string()
        name = "ferryman-bench"
        with BlobServiceClient.from_connection_string(connection, api_version="2023-11-03") as service:
            held = service.get_container_client(name)
            # Made once the emulator answers; what _answering closes is nothing of the emulator's.
            _answering(lambda: (held.exists() or held.create_container()) and io.BytesIO())
        sas = generate_container_sas(
            account,
            name,
            account_key=key,
            expiry=datetime.now(timezone.utc) + timedelta(days=7),
            permission=ContainerSasPermissions(read=True, add=True, create=True, write=True, list=True, delete=True),
        )
        endpoint = f"http://{host}:{port}/{account}"
        _EMULATED[account] = {"connection": connection, "key": key, "endpoint": endpoint}
        stack.callback(_EMULATED.pop, account, None)
        # Only this account is the emulator's: a real account named on the other side keeps
        # its endpoint check, its pool and its sign-in as they are.
        its_host = f"{account}.blob.core.windows.net"
        for module in (blob_source, blob_destination):
            if hasattr(module, "check_endpoint"):
                checked = module.check_endpoint

                def check(host_name: str, *a: Any, _checked: Any = checked, **k: Any) -> Any:
                    return Endpoint("192.0.2.10", False) if host_name == its_host else _checked(host_name, *a, **k)

                stack.enter_context(mock.patch.object(module, "check_endpoint", check))
        through_proxy, pool_of = object_store.proxied, object_store.pinned_pool
        stack.enter_context(
            mock.patch.object(
                object_store, "proxied", lambda host_name: host_name != its_host and through_proxy(host_name)
            )
        )

        def pool(host_name: str, address: str, **kw: Any) -> Any:
            if host_name == its_host:
                return urllib3.HTTPConnectionPool(host, port, **kw)
            return pool_of(host_name, address, **kw)

        stack.enter_context(mock.patch.object(object_store, "pinned_pool", pool))
        on_emulator = {"account_name": account, "azure_storage_endpoint": endpoint, "allow_http": "true"}
        for cls in (blob_destination.AzureBlobDestination, blob_source.AzureBlobSource):
            for attr in ("_location", "_delta_location"):
                if attr not in vars(cls):
                    continue
                inner = getattr(cls, attr)

                def emulated(self: Any, *a: Any, _inner: Any = inner, **k: Any) -> tuple:
                    found, options = _inner(self, *a, **k)
                    return found, ({**options, **on_emulator} if self._account == account else options)

                stack.enter_context(mock.patch.object(cls, attr, emulated))
        yield {"account": account, "container": name, "sas_token": sas}


@contextmanager
def server(db: str) -> Iterator[dict]:
    # A server of the benchmark's own, in a container with the image's default settings.
    from testcontainers.core.container import DockerContainer

    if db in STORED:
        with storage() as settings:
            yield settings
        return

    container = DockerContainer(IMAGES[db])
    match db:
        case "postgres":
            container = container.with_env("POSTGRES_PASSWORD", _PASSWORD).with_exposed_ports(5432)
        case "sqlserver":
            container = (
                container.with_env("ACCEPT_EULA", "Y").with_env("MSSQL_SA_PASSWORD", _PASSWORD).with_exposed_ports(1433)
            )
        case "mysql":
            # The one setting a change read needs that the image leaves off.
            container = (
                container.with_env("MYSQL_ROOT_PASSWORD", _PASSWORD)
                .with_exposed_ports(3306)
                .with_command("--binlog-row-metadata=FULL")
            )
        case _:
            raise ValueError(db)
    with container:
        host = container.get_container_host_ip()
        match db:
            case "postgres":
                settings = {
                    "host": host,
                    "port": int(container.get_exposed_port(5432)),
                    "dbname": "postgres",
                    "user": "postgres",
                    "password": _PASSWORD,
                }
            case "sqlserver":
                settings = {
                    "server": host,
                    "port": int(container.get_exposed_port(1433)),
                    "database": "master",
                    "user": "sa",
                    "password": _PASSWORD,
                    "encrypt": "no",
                    "trust_server_certificate": "yes",
                }
            case _:
                settings = {
                    "host": host,
                    "port": int(container.get_exposed_port(3306)),
                    "user": "root",
                    "password": _PASSWORD,
                }
        _answering(lambda: _connect(db, settings))
        if db == "sqlserver":
            with closing(_connect(db, settings)) as conn:
                conn.autocommit = True
                _run(
                    conn,
                    "CREATE DATABASE ferryman_bench",
                    # What a change tracking read needs of its database.
                    "ALTER DATABASE ferryman_bench SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 2 DAYS)",
                    "ALTER DATABASE ferryman_bench SET ALLOW_SNAPSHOT_ISOLATION ON",
                )
            settings["database"] = "ferryman_bench"
        yield settings


def _version(db: str, settings: dict) -> str:
    if db in STORED:
        import deltalake
        import pyarrow

        made_by = f"deltalake {deltalake.__version__}" if db == "delta" else f"pyarrow {pyarrow.__version__}"
        where = f"Azurite ({IMAGES['storage']})" if settings["account"] in _EMULATED else "Azure Blob Storage"
        return f"{made_by}, on {where}"
    with closing(_connect(db, settings)) as conn, closing(conn.cursor()) as cur:
        cur.execute("SELECT @@VERSION" if db == "sqlserver" else "SELECT version()")
        return str(cur.fetchone()[0]).splitlines()[0].strip()


def _machine() -> dict:
    cpu = platform.processor()
    memory = None
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
        memory = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30)
    except (OSError, ValueError):
        pass
    return {"cpu": cpu, "cores": os.cpu_count(), "memory_gb": memory, "system": platform.platform()}


def _commit() -> str | None:
    try:
        said = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True
        )
    except OSError:
        return None
    return said.stdout.strip() or None


def benchmark(
    source: tuple[str, dict],
    destination: tuple[str, dict],
    rows: int,
    say: Callable[[str], None] = print,
    changes: bool = True,
) -> dict:
    (source_db, source_settings), (destination_db, destination_settings) = source, destination
    # A change read only from a source that has one here, and only when asked for.
    change_read = CHANGE_READS.get(source_db) if changes else None
    tables = TARGETS if change_read else (FULL, INCREMENTAL)
    say(f"Making {rows:,} rows in the source")
    places = (
        (source_db, source_settings, SOURCE_NAMESPACE, (TABLE,)),
        (destination_db, destination_settings, DESTINATION_NAMESPACE, TARGETS),
    )
    # Both checked before either is touched: a refusal leaves the tables of an earlier benchmark.
    for place in places:
        check_namespace(*place)
    for place in places:
        make_namespace(*place)
    create_source_table(source_db, source_settings, change_read is not None)
    load(source_db, source_settings, range(1, rows + 1))

    timed: list[Timed] = []
    with tempfile.TemporaryDirectory() as directory:
        runs = Runs(directory, source, destination)
        try:
            full = runs.pipeline(FULL, ReadStrategy.FULL_LOAD)
            incremental = runs.pipeline(INCREMENTAL, ReadStrategy.INCREMENTAL)

            def run(pipeline: Pipeline, name: str) -> None:
                timed.append(runs.run(pipeline, name))
                say(f"{name}: {timed[-1].rows_read:,} rows in {timed[-1].seconds} s")

            followed = runs.pipeline(CHANGES, change_read) if change_read else None
            # A folder's files are never rewritten, so its change is new rows alone.
            moved = "1% of the rows new" if source_db == "parquet" else "2% of the rows new or changed"

            run(full, "Full load into an empty table")
            run(full, "Full load again, nothing changed")
            run(incremental, "Incremental, first run")
            if followed:
                run(followed, "Change read, first run")
            changed = change(source_db, source_settings, rows, 1)
            run(incremental, f"Incremental, {moved}")
            run(full, f"Full load, {moved}")
            if followed:
                run(followed, f"Change read, {moved}")
        finally:
            runs.close()

    checks = []
    for table in tables:
        say(f"Comparing {table} with the source, row by row")
        checks.append(
            compare(
                read(source_db, source_settings, SOURCE_NAMESPACE, TABLE),
                read(destination_db, destination_settings, DESTINATION_NAMESPACE, table),
                table,
            )
        )
    return {
        "ferryman": ferryman.VERSION,
        "commit": _commit(),
        "python": platform.python_version(),
        "machine": _machine(),
        "source": {"database": source_db, "version": _version(source_db, source_settings)},
        "destination": {"database": destination_db, "version": _version(destination_db, destination_settings)},
        "rows": rows,
        "rows_changed": changed,
        "columns": len(COLUMNS),
        "runs": [asdict(t) for t in timed],
        "checks": [{**asdict(c), "matches": c.matches} for c in checks],
    }


def as_markdown(result: dict) -> str:
    def cell(value: object) -> str:
        return "" if value is None else f"{value:,}" if isinstance(value, (int, float)) else str(value)

    lines = [
        f"{result['source']['database']} to {result['destination']['database']}, {result['rows']:,} rows",
        "",
        "| Run | Rows read | Seconds | Read and stage | Merge | Rows a second | Peak memory (MB) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in result["runs"]:
        cells = (
            r["name"],
            r["rows_read"],
            r["seconds"],
            r["read_and_stage_seconds"],
            r["merge_seconds"],
            r["rows_per_second"],
            r["peak_memory_mb"],
        )
        lines.append("| " + " | ".join(cell(c) for c in cells) + " |")
    lines.append("")
    for c in result["checks"]:
        outcome = "every row and value matches the source" if c["matches"] else "DOES NOT MATCH THE SOURCE"
        lines.append(
            f"{c['table']}: {outcome} ({c['source_rows']:,} source rows, {c['target_rows']:,} target rows, "
            f"{c['missing']:,} missing, {c['unexpected']:,} unexpected, {c['different']:,} different; "
            f"source fingerprint {c['fingerprint'][:16]})"
        )
        lines.extend(f"  {example}" for example in c["examples"])
    return "\n".join(lines)


def _settings(path: str | None) -> dict | None:
    return None if path is None else json.loads(Path(path).read_text())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Time Ferryman's loads of a fixed table and check what landed.")
    parser.add_argument("--source", choices=SOURCES, default="postgres")
    parser.add_argument("--destination", choices=DESTINATIONS, default="postgres")
    parser.add_argument("--rows", type=int, default=1_000_000)
    parser.add_argument(
        "--source-settings", help="a JSON file of connection settings, for a server of yours in place of a container"
    )
    parser.add_argument("--destination-settings", help="the same, for the destination")
    parser.add_argument(
        "--no-change-read",
        action="store_true",
        help="leave out the change read (SQL Server change tracking, MySQL's binary log), for a server that has it off",
    )
    parser.add_argument("--output", help="write the result here as JSON")
    args = parser.parse_args(argv)
    if args.rows < 1:
        parser.error("--rows must be at least 1")

    with ExitStack() as stack:
        source = _settings(args.source_settings) or stack.enter_context(server(args.source))
        destination = _settings(args.destination_settings)
        if destination is None:
            # Files into a Delta table use one emulator: the connectors are pointed at one at a time.
            both_stored = args.source in STORED and args.destination in STORED and source["account"] in _EMULATED
            destination = source if both_stored else stack.enter_context(server(args.destination))
        result = benchmark(
            (args.source, source), (args.destination, destination), args.rows, changes=not args.no_change_read
        )
    if args.output:
        Path(args.output).write_text(json.dumps(result, indent=2) + "\n")
    print()
    print(as_markdown(result))
    return 0 if all(c["matches"] for c in result["checks"]) else 1


if __name__ == "__main__":
    sys.exit(main())
