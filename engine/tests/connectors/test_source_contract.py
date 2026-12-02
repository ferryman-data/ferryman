# What every source must do (#434): each case runs a real run (RunExecutor, the control plane on
# SQLite) against every source, through an adapter that makes and changes its data, with a
# destination that only records what it was handed. A new source is not done until it passes, or
# `OUTCOMES` names how it differs and why: that table is the honest comparison, and
# docs/site/limits.md says the same. The per-connector test files stay beside this one; a case
# moves here only when it holds for every source.
import json
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from time import monotonic, sleep
from typing import Any
from unittest.mock import MagicMock

import pytest

from ferryman.alerts import headline
from ferryman.connectors.base import BaseSource, JsonText, ServerText, SourceSchema
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.db.models.pipeline_run import PipelineRun
from ferryman.db.models.run_claim import RunClaim
from ferryman.enums import DeleteStrategy, Operation, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker.executor import RunExecutor

# The fixtures the Blob Storage and Cosmos DB tests use: a fake Storage service over Delta tables
# on the local disk (Azurite can't read a table's changes), and a fake Cosmos DB client. They prove
# what the connector does with a service's answers, not the service itself.
from tests.connectors.test_azure_blob import NOW, SAS, delta, storage  # noqa: F401 -- fixtures used by name
from tests.connectors.test_azure_cosmos import KEY, _document, cosmos  # noqa: F401 -- fixture used by name
from tests.worker.conftest import fake_destination

# Each row is (id, name, at): `at` orders the rows as the source's cursor does, None for a row
# with no cursor value.
Rows = list[tuple[int, str, int | None]]

# Names that need quoting in every dialect: a space, a dot, both quote characters and a bracket.
ODD_TABLE = 'Odd.Table-1 "q"'
ODD_COLUMNS = ["a b", 'q"t', "x]y"]
ODD_CURSOR = "up.date"  # where the cursor is a column of the table


def _until(check, timeout=10.0) -> bool:
    # Polls check() until it holds or the time is up: a thread has reached a wait no event marks.
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if check():
            return True
        sleep(0.05)
    return False


@dataclass
class Source:
    name: str
    kind: type[BaseSource]
    connector: str  # the registry's name, as a connection stores it
    config: dict
    options: dict | None  # read_config.options
    key: list[str]
    cursor: str  # the column an INCREMENTAL read follows
    row_id: Any  # (record data) -> the row's id
    table: Any  # (rows) -> stream: a table holding these rows
    put: Any  # (stream, rows) -> adds these rows, or replaces those with the same id
    typed: Any  # () -> stream: a table of one row, a column of each kind the source has
    changes: Any  # () -> Changes, or None: the source has no change read
    unreadable: Any  # (value) -> (stream, options) whose read fails on a row holding value, or None
    odd: Any  # () -> (stream, put, cursor): ODD_TABLE with ODD_COLUMNS, each holding the row's name
    stall: Any  # (stream) -> (release, blocked): the next read of stream waits in the source's I/O; or None


@dataclass
class Changes:
    strategy: ReadStrategy
    config: dict
    stream: str  # holds (1, a), (2, b), (3, c)
    apply: Any  # () -> inserts 4, renames 2, deletes 1 and changes 3's key to 5
    current: Any  # () -> {id: name} as the source holds it now


# Where a source differs, on purpose: case -> (outcome, why). Read by the cases below.
OUTCOMES: dict[str, dict[str, tuple[Any, str]]] = {
    # Whether a read reads again the rows at its watermark, under MERGE and under APPEND.
    "at_watermark": {
        "postgres": ({"MERGE": True, "APPEND": False}, "the engine's rule: >= under MERGE, > under APPEND"),
        "azuresql": ({"MERGE": True, "APPEND": False}, "the engine's rule"),
        "mysql": ({"MERGE": True, "APPEND": False}, "the engine's rule"),
        "delta": ({"MERGE": True, "APPEND": False}, "the engine's rule, as delta-rs's predicate"),
        "files": (
            {"MERGE": False, "APPEND": False},
            "a file is the unit, and the files already read are kept by name and ETag: never read again",
        ),
        "cosmos": (
            {"MERGE": True, "APPEND": True},
            "_ts is whole seconds and a query has no snapshot: always >=, writes dedup on the key",
        ),
    },
    # Whether a row with no cursor value is read on every run.
    "null_cursor": {
        "postgres": (True, "the engine's rule: c >= w OR c IS NULL"),
        "azuresql": (True, "the engine's rule"),
        "mysql": (True, "the engine's rule"),
        "delta": (True, "the engine's rule"),
        "files": (None, "the cursor is a file's Last-Modified, which every file has"),
        "cosmos": (None, "the cursor is _ts, which every document has"),
    },
    # What cancel() from another thread stops: the call the read waits in, or the read before its
    # next batch.
    "cancel": {
        "postgres": ("call", "libpq sends the cancel on a connection of its own: the waiting query fails"),
        "azuresql": ("call", "SQLCancel on the statement the read waits in"),
        "mysql": ("call", "KILL QUERY from a connection of its own: the waiting statement fails"),
        "delta": ("batch", "delta-rs can't be interrupted: the read stops before the next batch it hands over"),
        "files": ("call", "a file's fetch stops at its next chunk; a file already fetched is read to its end"),
        "cosmos": ("call", "the read stops at its next document; a page already requested finishes first"),
    },
    # How a capped read stops: at the row cap, at the end of the file that reaches it, or not at all.
    "row_cap": {
        "postgres": ("rows", "reads in (cursor, key) order"),
        "azuresql": ("rows", "reads in (cursor, key) order"),
        "mysql": ("rows", "reads in (cursor, key) order"),
        "delta": ("refused", "a Delta table is scanned unordered: ordering it would sort the table each run"),
        "files": ("files", "a file is read whole, in (Last-Modified, name) order"),
        "cosmos": ("refused", "a query in _ts order across partitions can't resume at a key"),
    },
    # Whether a change read hears of a delete, a changed key's old row included; None for a source
    # with no change read.
    "change_deletes": {
        "postgres": (True, "the write-ahead log carries each delete"),
        "azuresql": (True, "change tracking lists each deleted key"),
        "mysql": (True, "the binary log carries each delete"),
        "delta": (True, "the change data feed carries each delete"),
        "files": (None, "a folder of files has no change read"),
        "cosmos": (
            False,
            "the change feed's latest version mode gives each document as it now is, and never a delete: "
            "the pipeline takes only the delete strategy IGNORE",
        ),
    },
}


def _outcome(case: str, source: Source):
    return OUTCOMES[case][source.name][0]


# Adapters ------------------------------------------------------------------------------------------


def _postgres(request) -> Source:
    import psycopg2

    from ferryman.connectors.sources.postgres import PostgresSource

    config = request.getfixturevalue("pg_config")

    def run(config, *statements):
        conn = psycopg2.connect(**config)
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                for sql, *params in statements:
                    cur.execute(sql, params)
                return cur.fetchall() if cur.description else None
        finally:
            conn.close()

    def put(stream, rows, on=config):
        for row in rows:
            run(
                on,
                (
                    f"INSERT INTO public.{stream} VALUES (%s, %s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name, seq = EXCLUDED.seq",
                    *row,
                ),
            )

    def table(rows):
        stream = f"t_{uuid.uuid4().hex[:10]}"
        run(config, (f"CREATE TABLE public.{stream} (id integer PRIMARY KEY, name text, seq integer)",))
        put(stream, rows)
        return stream

    def typed():
        run(
            config,
            (
                "CREATE TABLE public.typed (id integer PRIMARY KEY, name text, amount numeric(12,2), "
                "ratio double precision, flag boolean, born date, at timestamptz, doc jsonb, "
                "ref uuid, bin bytea, xs integer[], tags text[], tm time, span interval, local timestamp)",
            ),
            (
                "INSERT INTO public.typed VALUES (1, 'a', 12.50, 0.25, true, '2026-01-02', "
                "'2026-01-02 03:04:05.123456+00', '{\"a\": 1.0}', 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', "
                "'\\x00ff', '{1,NULL,3}', '{a,b}', '03:04:05.123456', '1 day 02:00:00', '2026-01-02 03:04:05')",
            ),
        )
        return "typed"

    def changes():
        cdc = request.getfixturevalue("cdc_pg_config")
        run(cdc, ("CREATE TABLE public.c (id integer PRIMARY KEY, name text)",))
        run(cdc, ("INSERT INTO public.c VALUES (1, 'a'), (2, 'b'), (3, 'c')",))
        return Changes(
            strategy=ReadStrategy.CDC,
            config=cdc,
            stream="c",
            apply=lambda: run(
                cdc,
                ("INSERT INTO public.c VALUES (4, 'd')",),
                ("UPDATE public.c SET name = 'bb' WHERE id = 2",),
                ("DELETE FROM public.c WHERE id = 1",),
                ("UPDATE public.c SET id = 5 WHERE id = 3",),
            ),
            current=lambda: dict(run(cdc, ("SELECT id, name FROM public.c",))),
        )

    def odd():
        q = '"' + ODD_TABLE.replace('"', '""') + '"'
        names = ", ".join('"' + c.replace('"', '""') + '" text' for c in ODD_COLUMNS)
        run(config, (f'CREATE TABLE public.{q} (id integer PRIMARY KEY, {names}, "{ODD_CURSOR}" integer)',))

        def put_odd(stream, rows):
            for id_, name, at in rows:
                run(config, (f"INSERT INTO public.{q} VALUES (%s, %s, %s, %s, %s)", id_, name, name, name, at))

        return ODD_TABLE, put_odd, ODD_CURSOR

    def stall(stream):
        # Another session holds the table: the read waits for its lock, seen as one not granted.
        conn = psycopg2.connect(**config)
        conn.cursor().execute(f"LOCK TABLE public.{stream} IN ACCESS EXCLUSIVE MODE")

        def release():
            conn.rollback()
            conn.close()

        def waiting():
            [(n,)] = run(
                config, (f"SELECT count(*) FROM pg_locks WHERE NOT granted AND relation = 'public.{stream}'::regclass",)
            )
            return n > 0

        return release, lambda timeout: _until(waiting, timeout)

    def unreadable(value):
        # A view whose conversion fails on one row: the read, not Ferryman, meets the value.
        stream = f"v_{uuid.uuid4().hex[:10]}"
        run(
            config,
            (f"CREATE TABLE public.{stream}_raw (id integer PRIMARY KEY, n text)",),
            (f"INSERT INTO public.{stream}_raw VALUES (1, '1'), (2, %s)", value),
            (f"CREATE VIEW public.{stream} AS SELECT id, n::integer AS n FROM public.{stream}_raw",),
        )
        return stream, None

    return Source(
        name="postgres",
        kind=PostgresSource,
        connector="postgres",
        config=config,
        options=None,
        key=["id"],
        cursor="seq",
        row_id=lambda data: data["id"],
        table=table,
        put=put,
        typed=typed,
        changes=changes,
        unreadable=unreadable,
        odd=odd,
        stall=stall,
    )


def _azuresql(request) -> Source:
    # The fixture first: without the ODBC driver it skips (the engine job), where importing
    # pyodbc first failed every case; the azure-sql job runs them.
    config = request.getfixturevalue("mssql_config")
    import pyodbc

    from ferryman.connectors.sources.azure_sql import AzureSqlSource
    from ferryman.connectors.sqlserver import _build_connection_string

    def run(config, *statements):
        conn = pyodbc.connect(_build_connection_string(config), autocommit=True)
        try:
            cur = conn.cursor()
            for sql, *params in statements:
                cur.execute(sql, *params)
            try:
                return [tuple(r) for r in cur.fetchall()]
            except pyodbc.ProgrammingError:
                return None
        finally:
            conn.close()

    def put(stream, rows):
        for id_, name, at in rows:
            run(
                config,
                (f"DELETE FROM dbo.{stream} WHERE id = ?", id_),
                (f"INSERT INTO dbo.{stream} VALUES (?, ?, ?)", id_, name, at),
            )

    def table(rows):
        stream = f"t_{uuid.uuid4().hex[:10]}"
        run(config, (f"CREATE TABLE dbo.{stream} (id int NOT NULL PRIMARY KEY, name nvarchar(20), seq int NULL)",))
        put(stream, rows)
        return stream

    def typed():
        stream = f"typed_{uuid.uuid4().hex[:10]}"
        run(
            config,
            (
                f"CREATE TABLE dbo.{stream} (id int NOT NULL PRIMARY KEY, name nvarchar(50), amount decimal(12,2), "
                "ratio float, flag bit, born date, at datetimeoffset, doc nvarchar(max), "
                "ref uniqueidentifier, bin varbinary(16), tm time, tm3 time(3), local datetime2(3), "
                "small smallint, big bigint, real_ real, money_ money, code varchar(10))",
            ),
            (
                f"INSERT INTO dbo.{stream} VALUES (1, N'a', 12.50, 0.25, 1, '2026-01-02', "
                "'2026-01-02 03:04:05.1234567 +00:00', N'{\"a\": 1.0}', 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', "
                "0x00ff, '03:04:05.1234567', '03:04:05.123', '2026-01-02 03:04:05.123', 7, 9000000000, 0.5, "
                "12.3456, 'abc')",
            ),
        )
        return stream

    def changes():
        # tempdb can't be change-tracked: a database of its own, as test_azure_sql.py's.
        run(config, ("IF DB_ID('dr_contract') IS NULL CREATE DATABASE dr_contract",))
        ct = {**config, "database": "dr_contract"}
        run(
            ct,
            (
                "IF CHANGE_TRACKING_CURRENT_VERSION() IS NULL ALTER DATABASE dr_contract "
                "SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 2 DAYS, AUTO_CLEANUP = ON)",
            ),
            ("ALTER DATABASE dr_contract SET ALLOW_SNAPSHOT_ISOLATION ON",),
        )
        stream = f"c_{uuid.uuid4().hex[:10]}"
        run(
            ct,
            (f"CREATE TABLE dbo.{stream} (id int NOT NULL PRIMARY KEY, name nvarchar(20))",),
            (f"ALTER TABLE dbo.{stream} ENABLE CHANGE_TRACKING",),
            (f"INSERT INTO dbo.{stream} VALUES (1, N'a'), (2, N'b'), (3, N'c')",),
        )
        return Changes(
            strategy=ReadStrategy.CHANGE_TRACKING,
            config=ct,
            stream=stream,
            apply=lambda: run(
                ct,
                (f"INSERT INTO dbo.{stream} VALUES (4, N'd')",),
                (f"UPDATE dbo.{stream} SET name = N'bb' WHERE id = 2",),
                (f"DELETE FROM dbo.{stream} WHERE id = 1",),
                (f"UPDATE dbo.{stream} SET id = 5 WHERE id = 3",),
            ),
            current=lambda: dict(run(ct, (f"SELECT id, name FROM dbo.{stream}",))),
        )

    def odd():
        def ident(name):
            return "[" + name.replace("]", "]]") + "]"

        names = ", ".join(f"{ident(c)} nvarchar(20)" for c in ODD_COLUMNS)
        run(
            config,
            (f"CREATE TABLE dbo.{ident(ODD_TABLE)} (id int NOT NULL PRIMARY KEY, {names}, {ident(ODD_CURSOR)} int)",),
        )

        def put_odd(stream, rows):
            for id_, name, at in rows:
                run(config, (f"INSERT INTO dbo.{ident(ODD_TABLE)} VALUES (?, ?, ?, ?, ?)", id_, name, name, name, at))

        return ODD_TABLE, put_odd, ODD_CURSOR

    def stall(stream):
        # Another session holds the table: the read waits for its lock, seen as a request it blocks.
        conn = pyodbc.connect(_build_connection_string(config), autocommit=False)
        holder = conn.cursor().execute("SELECT @@SPID").fetchone()[0]
        conn.cursor().execute(f"SELECT TOP 1 1 FROM dbo.{stream} WITH (TABLOCKX, HOLDLOCK)").fetchall()

        def release():
            conn.rollback()
            conn.close()

        def waiting():
            [(n,)] = run(config, ("SELECT COUNT(*) FROM sys.dm_exec_requests WHERE blocking_session_id = ?", holder))
            return n > 0

        return release, lambda timeout: _until(waiting, timeout)

    def unreadable(value):
        stream = f"v_{uuid.uuid4().hex[:10]}"
        run(
            config,
            (f"CREATE TABLE dbo.{stream}_raw (id int NOT NULL PRIMARY KEY, n nvarchar(50))",),
            (f"INSERT INTO dbo.{stream}_raw VALUES (1, N'1'), (2, ?)", value),
            (f"CREATE VIEW dbo.{stream} AS SELECT id, CONVERT(int, n) AS n FROM dbo.{stream}_raw",),
        )
        return stream, None

    return Source(
        name="azuresql",
        kind=AzureSqlSource,
        connector="azuresql",
        config=config,
        options=None,
        key=["id"],
        cursor="seq",
        row_id=lambda data: data["id"],
        table=table,
        put=put,
        typed=typed,
        changes=changes,
        unreadable=unreadable,
        odd=odd,
        stall=stall,
    )


def _mysql(request) -> Source:
    import pymysql

    from ferryman.connectors.sources.mysql import MySqlSource

    config = request.getfixturevalue("mysql_config")

    def connect():
        return pymysql.connect(**config, autocommit=True)

    def run(*statements):
        conn = connect()
        try:
            with conn.cursor() as cur:
                for sql, *params in statements:
                    cur.execute(sql, params or None)
                return cur.fetchall()
        finally:
            conn.close()

    def put(stream, rows):
        for row in rows:
            run((f"REPLACE INTO `{stream}` VALUES (%s, %s, %s)", *row))

    def table(rows):
        stream = f"t_{uuid.uuid4().hex[:10]}"
        run((f"CREATE TABLE `{stream}` (id int PRIMARY KEY, name varchar(20), seq int)",))
        put(stream, rows)
        return stream

    def typed():
        run(
            (
                "CREATE TABLE typed (id int PRIMARY KEY, name varchar(50), amount decimal(12,2), ratio double, "
                "flag tinyint(1), born date, at timestamp(6) NULL, doc json, bin varbinary(16), tm time(6), "
                "local datetime(3), small smallint, big bigint, huge bigint unsigned, real_ float, bits bit(10), "
                "kind enum('x', 'y'), tags set('p', 'q'), yr year, body text, pic blob, code char(5), fixed binary(4))",
            ),
            (
                "INSERT INTO typed VALUES (1, 'a', 12.50, 0.25, 1, '2026-01-02', '2026-01-02 03:04:05.123456', "
                "'{\"a\": 1.0}', x'00ff', '03:04:05.123456', '2026-01-02 03:04:05.123', 7, 9000000000, "
                "18446744073709551615, 0.5, b'101', 'y', 'p,q', 2026, 'hello', x'0102', 'ab', x'01')",
            ),
        )
        return "typed"

    def changes():
        run(
            ("CREATE TABLE c (id int PRIMARY KEY, name varchar(20))",),
            ("INSERT INTO c VALUES (1, 'a'), (2, 'b'), (3, 'c')",),
        )
        return Changes(
            strategy=ReadStrategy.CDC,
            config=config,
            stream="c",
            apply=lambda: run(
                ("INSERT INTO c VALUES (4, 'd')",),
                ("UPDATE c SET name = 'bb' WHERE id = 2",),
                ("DELETE FROM c WHERE id = 1",),
                ("UPDATE c SET id = 5 WHERE id = 3",),
            ),
            current=lambda: dict(run(("SELECT id, name FROM c",))),
        )

    def odd():
        q = "`" + ODD_TABLE + "`"
        names = ", ".join(f"`{c}` varchar(20)" for c in ODD_COLUMNS)
        run((f"CREATE TABLE {q} (id int PRIMARY KEY, {names}, `{ODD_CURSOR}` int)",))

        def put_odd(stream, rows):
            for id_, name, at in rows:
                run((f"INSERT INTO {q} VALUES (%s, %s, %s, %s, %s)", id_, name, name, name, at))

        return ODD_TABLE, put_odd, ODD_CURSOR

    def stall(stream):
        # Another session holds the table: the read waits for its metadata lock.
        conn = connect()
        conn.cursor().execute(f"LOCK TABLES `{stream}` WRITE")

        def release():
            conn.cursor().execute("UNLOCK TABLES")
            conn.close()

        def waiting():
            [(n,)] = run(
                ("SELECT COUNT(*) FROM information_schema.processlist WHERE state = 'Waiting for table metadata lock'",)
            )
            return n > 0

        return release, lambda timeout: _until(waiting, timeout)

    def unreadable(value):
        # A view whose conversion fails on one row: the read, not Ferryman, meets the value.
        stream = f"v_{uuid.uuid4().hex[:10]}"
        run(
            (f"CREATE TABLE `{stream}_raw` (id int PRIMARY KEY, n varchar(50))",),
            (f"INSERT INTO `{stream}_raw` VALUES (1, '1'), (2, %s)", value),
            (f"CREATE VIEW `{stream}` AS SELECT id, CAST(n AS JSON) AS n FROM `{stream}_raw`",),
        )
        return stream, None

    return Source(
        name="mysql",
        kind=MySqlSource,
        connector="mysql",
        config=config,
        options=None,
        key=["id"],
        cursor="seq",
        row_id=lambda data: data["id"],
        table=table,
        put=put,
        typed=typed,
        changes=changes,
        unreadable=unreadable,
        odd=odd,
        stall=stall,
    )


def _delta(request) -> Source:
    # Tables on the local disk, read through delta-rs as from Storage (test_azure_blob.py's
    # `delta`): Azurite can't read a table's changes.
    import pyarrow as pa
    from deltalake import DeltaTable, write_deltalake

    from ferryman.connectors.sources.azure_blob import AzureBlobSource

    place = request.getfixturevalue("delta")
    schema = pa.schema([("id", pa.int64()), ("name", pa.string()), ("seq", pa.int64())])

    def frame(rows):
        return pa.table({"id": [r[0] for r in rows], "name": [r[1] for r in rows], "seq": [r[2] for r in rows]}, schema)

    def put(stream, rows):
        (
            DeltaTable(str(place(stream)))
            .merge(frame(rows), "t.id = s.id", source_alias="s", target_alias="t")
            .when_matched_update_all()
            .when_not_matched_insert_all()
            .execute()
        )

    def table(rows):
        stream = f"t_{uuid.uuid4().hex[:10]}"
        write_deltalake(str(place(stream)), frame(rows))
        return stream

    def typed():
        stream = f"typed_{uuid.uuid4().hex[:10]}"
        write_deltalake(
            str(place(stream)),
            pa.table(
                {
                    "id": pa.array([1], pa.int64()),
                    "name": ["a"],
                    "amount": pa.array([Decimal("12.50")], pa.decimal128(12, 2)),
                    "ratio": [0.25],
                    "flag": [True],
                    "born": pa.array([date(2026, 1, 2)], pa.date32()),
                    "at": pa.array(
                        [datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc)], pa.timestamp("us", "UTC")
                    ),
                    "local": pa.array([datetime(2026, 1, 2, 3, 4, 5)], pa.timestamp("us")),
                    "bin": pa.array([b"\x00\xff"], pa.binary()),
                    "xs": pa.array([[1, None, 3]], pa.list_(pa.int64())),
                    "small": pa.array([7], pa.int16()),
                    "f32": pa.array([0.5], pa.float32()),
                    "st": pa.array([{"a": 1}], pa.struct([("a", pa.int64())])),
                }
            ),
        )
        return stream

    def odd():
        # A folder may hold any of these characters; the columns are the table's own.
        stream = f"{ODD_TABLE} {uuid.uuid4().hex[:6]}"

        def put_odd(stream, rows):
            columns = {"id": pa.array([r[0] for r in rows], pa.int64())}
            columns |= {c: [r[1] for r in rows] for c in ODD_COLUMNS}
            columns[ODD_CURSOR] = pa.array([r[2] for r in rows], pa.int64())
            write_deltalake(str(place(stream)), pa.table(columns), mode="append")

        return stream, put_odd, ODD_CURSOR

    def changes():
        stream = f"c_{uuid.uuid4().hex[:10]}"
        path = str(place(stream))
        write_deltalake(
            path,
            pa.table({"id": pa.array([1, 2, 3], pa.int64()), "name": ["a", "b", "c"]}),
            configuration={"delta.enableChangeDataFeed": "true"},
        )

        def apply():
            write_deltalake(path, pa.table({"id": pa.array([4], pa.int64()), "name": ["d"]}), mode="append")
            DeltaTable(path).update(predicate="id = 2", updates={"name": "'bb'"})
            DeltaTable(path).delete("id = 1")
            DeltaTable(path).update(predicate="id = 3", updates={"id": "5"})

        return Changes(
            strategy=ReadStrategy.CDC,
            config=config,
            stream=stream,
            apply=apply,
            current=lambda: {r["id"]: r["name"] for r in DeltaTable(path).to_pyarrow_table().to_pylist()},
        )

    config = {"account": "acct", "container": "data", "sas_token": SAS}
    return Source(
        name="delta",
        kind=AzureBlobSource,
        connector="azureblob",
        config=config,
        options={"file_format": "delta"},
        key=["id"],
        cursor="seq",
        row_id=lambda data: data["id"],
        table=table,
        put=put,
        typed=typed,
        changes=changes,
        unreadable=lambda value: None,
        odd=odd,
        stall=None,
    )


def _files(request) -> Source:
    from ferryman.connectors.sources.azure_blob import AzureBlobSource

    config = {"account": "acct", "container": "data", "sas_token": SAS}
    return _folder_of_files("files", AzureBlobSource, "azureblob", config, request.getfixturevalue("storage"))


def _s3files(request) -> Source:
    # The same folder in Amazon S3: the reading is one class (FolderSource), the store another.
    from ferryman.connectors.sources.s3 import S3Source
    from tests.connectors.s3_fake import KEY_ID, KEY_SECRET, REGION

    config = {"region": REGION, "bucket": "data", "access_key_id": KEY_ID, "secret_access_key": KEY_SECRET}
    return _folder_of_files("s3files", S3Source, "s3", config, request.getfixturevalue("s3"))


def _folder_of_files(name, kind, connector, config, blobs) -> Source:
    # A folder of CSV files: a row's cursor is its file's Last-Modified, so the rows of one `at`
    # are one file, written that many minutes into the hour before NOW.
    written = iter(range(1_000_000))

    def put(stream, rows):
        by_at: dict = {}
        for id_, name, at in rows:
            by_at.setdefault(at, []).append(f"{id_},{name}")
        for at, lines in by_at.items():
            body = "\n".join(["id,name", *lines]).encode() + b"\n"
            blobs.put(f"{stream}/{next(written):06d}.csv", body, NOW - timedelta(hours=1) + timedelta(minutes=at))

    def table(rows):
        stream = f"t_{uuid.uuid4().hex[:10]}"
        put(stream, rows)
        return stream

    def typed():
        stream = f"typed_{uuid.uuid4().hex[:10]}"
        blobs.put(
            f"{stream}/a.csv",
            b"id,name,amount,ratio,flag,born,at\n1,a,12.50,0.25,true,2026-01-02,2026-01-02T03:04:05.123456+00:00\n",
            NOW - timedelta(hours=1),
        )
        return stream

    def odd():
        stream = f"{ODD_TABLE} {uuid.uuid4().hex[:6]}"

        def put_odd(stream, rows):
            header = ",".join(["id", *('"' + c.replace('"', '""') + '"' for c in ODD_COLUMNS)])
            for id_, name, at in rows:
                body = f"{header}\n{id_},{name},{name},{name}\n".encode()
                blobs.put(f"{stream}/{next(written):06d}.csv", body, NOW - timedelta(hours=1) + timedelta(minutes=at))

        return stream, put_odd, "_file_modified_at"

    def stall(stream):
        # Storage answers no GET until released, as a slow one would.
        go, entered = threading.Event(), threading.Event()

        def held(name):
            entered.set()
            go.wait(30)

        blobs.on_get = held
        return go.set, entered.wait

    def unreadable(value):
        # JSON Lines, typed from the newest _SAMPLE_FILES (CSV's columns are text, which any value
        # fits): a file older than them holds text where they hold a whole number.
        from ferryman.connectors.folder_source import _SAMPLE_FILES

        stream = f"u_{uuid.uuid4().hex[:10]}"
        blobs.put(f"{stream}/old.jsonl", json.dumps({"id": 0, "n": value}).encode(), NOW - timedelta(days=1))
        for i in range(_SAMPLE_FILES):
            body = json.dumps({"id": i + 1, "n": i}).encode()
            blobs.put(f"{stream}/{i:03d}.jsonl", body, NOW - timedelta(hours=1) + timedelta(minutes=i))
        return stream, {"file_format": "jsonl"}

    return Source(
        name=name,
        kind=kind,
        connector=connector,
        config=config,
        options={"file_format": "csv"},
        key=["id"],
        cursor="_file_modified_at",
        row_id=lambda data: int(data["id"]),
        table=table,
        put=put,
        typed=typed,
        changes=lambda: None,
        unreadable=unreadable,
        odd=odd,
        stall=stall,
    )


def _cosmos(request) -> Source:
    # A container in the fake Cosmos DB account (test_azure_cosmos.py's): a row's cursor is its
    # document's _ts, `at` seconds into a fixed minute.
    from ferryman.connectors.sources.azure_cosmos import AzureCosmosSource
    from tests.connectors.test_azure_cosmos import FakeContainer

    account = request.getfixturevalue("cosmos")
    since = 1_790_000_000

    def put(stream, rows):
        documents = account.containers[stream].documents
        for id_, name, at in rows:
            documents[:] = [d for d in documents if d["id"] != str(id_)]
            documents.append(_document(str(id_), since + at, name=name))

    def table(rows):
        stream = f"t_{uuid.uuid4().hex[:10]}"
        account.containers[stream] = FakeContainer(stream)
        put(stream, rows)
        return stream

    def typed():
        stream = f"typed_{uuid.uuid4().hex[:10]}"
        account.containers[stream] = FakeContainer(stream)
        account.containers[stream].documents.append(
            _document(
                "1", since, name="a", amount=12.5, flag=True, count=3, doc={"a": 1.0}, xs=[1, None, 3], nothing=None
            )
        )
        return stream

    def odd():
        # A container's name can't hold a slash, a backslash, ? or #; these it can.
        stream = f"{ODD_TABLE} {uuid.uuid4().hex[:6]}"
        account.containers[stream] = FakeContainer(stream)

        def put_odd(stream, rows):
            for id_, name, at in rows:
                account.containers[stream].documents.append(
                    _document(str(id_), since + at, **dict.fromkeys(ODD_COLUMNS, name))
                )

        return stream, put_odd, "_ts"

    def stall(stream):
        # The next page waits until released, as a slow one would; the first document is in hand.
        go, entered = threading.Event(), threading.Event()

        def held():
            entered.set()
            go.wait(30)

        account.containers[stream].between_pages = held
        return go.set, entered.wait

    def unreadable(value):
        # A document older than the newest _SAMPLE_DOCUMENTS, which typed the property a whole number.
        from ferryman.connectors.sources.azure_cosmos import _SAMPLE_DOCUMENTS

        stream = f"u_{uuid.uuid4().hex[:10]}"
        account.containers[stream] = FakeContainer(stream)
        documents = account.containers[stream].documents
        documents.append(_document("0", since - 1, n=value))
        documents.extend(_document(str(i + 1), since + i, n=i) for i in range(_SAMPLE_DOCUMENTS))
        return stream, None

    def changes():
        stream = table([(1, "a", 1), (2, "b", 2), (3, "c", 3)])
        documents = account.containers[stream].documents

        def apply():
            put(stream, [(4, "d", 4), (2, "bb", 5), (5, "c", 6)])
            documents[:] = [d for d in documents if d["id"] not in ("1", "3")]

        return Changes(
            strategy=ReadStrategy.CDC,
            config={"account": "contoso-orders", "database": "sales", "key": KEY},
            stream=stream,
            apply=apply,
            current=lambda: {int(d["id"]): d["name"] for d in documents},
        )

    return Source(
        name="cosmos",
        kind=AzureCosmosSource,
        connector="azurecosmos",
        config={"account": "contoso-orders", "database": "sales", "key": KEY},
        options=None,
        key=["_partition_key", "id"],
        cursor="_ts",
        row_id=lambda data: int(data["id"]),
        table=table,
        put=put,
        typed=typed,
        changes=changes,
        unreadable=unreadable,
        odd=odd,
        stall=stall,
    )


# Amazon S3's folders are read by the class Azure Blob Storage's are (FolderSource), so where a
# folder of files differs on purpose, it differs the same way and for the same reason.
for _outcomes in OUTCOMES.values():
    _outcomes["s3files"] = _outcomes["files"]

ADAPTERS = {
    "postgres": _postgres,
    "azuresql": _azuresql,
    "mysql": _mysql,
    "delta": _delta,
    "files": _files,
    "s3files": _s3files,
    "cosmos": _cosmos,
}


@pytest.fixture(params=list(ADAPTERS))
def source(request) -> Source:
    return ADAPTERS[request.param](request)


# Running ------------------------------------------------------------------------------------------


@dataclass
class Ran:
    run: PipelineRun
    records: list  # what the destination was handed, in order
    schema: SourceSchema | None  # what it was told the columns are


class _Pipeline:
    # A pipeline of `source`'s, run as a worker runs it: a fresh connector each run, the
    # executor's own state and checkpoint, a destination that records.
    def __init__(
        self,
        session,
        tenant,
        source: Source,
        stream,
        strategy,
        write_mode=WriteMode.MERGE,
        cap=None,
        config=None,
        options=None,
        cursor=None,
        delete_strategy=None,
    ):
        self.session, self.source = session, source
        src = Connection(
            is_source=True,
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=f"src-{uuid.uuid4().hex[:8]}",
            connector=source.connector,
            config=config or source.config,
        )
        dst = Connection(
            is_destination=True,
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=f"dst-{uuid.uuid4().hex[:8]}",
            connector="fake",
            config={},
        )
        session.add_all([src, dst])
        session.flush()
        read_config: dict = {}
        if strategy == ReadStrategy.INCREMENTAL:
            read_config["cursor_column"] = cursor or source.cursor
        if (options or source.options) is not None:
            read_config["options"] = options or source.options
        self.pipeline = Pipeline(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name=f"contract-{uuid.uuid4().hex[:8]}",
            source_config_id=src.id,
            destination_config_id=dst.id,
            stream=stream,
            read_strategy=strategy,
            primary_key_columns=source.key,
            write_mode=write_mode,
            delete_strategy=delete_strategy
            or (
                DeleteStrategy.HARD_DELETE
                if strategy in (ReadStrategy.CDC, ReadStrategy.CHANGE_TRACKING) and source.kind.change_read_deletes
                else DeleteStrategy.IGNORE
            ),
            read_config=read_config,
            schedule_type=ScheduleType.MANUAL,
            status=PipelineStatus.ACTIVE,
            max_rows_per_run=cap,
        )
        session.add(self.pipeline)
        session.commit()

    def run(self) -> Ran:
        records: list = []
        dst = fake_destination()
        dst.write_staging.side_effect = lambda staging, batch: records.extend(batch)
        dst.apply_changes.return_value = dst.merge_to_final.return_value
        registry = MagicMock()
        registry.source_type.return_value = self.source.kind
        registry.get_source.side_effect = lambda name, **settings: self.source.kind(**settings)
        registry.destination_type.return_value = registry.get_destination.return_value = dst
        run = PipelineRun(
            id=uuid.uuid4(),
            tenant_id=self.pipeline.tenant_id,
            pipeline_id=self.pipeline.id,
            status=RunStatus.CLAIMED,
            queued_at=datetime.now(timezone.utc),
            worker_id="w0",
            claim_token=uuid.uuid4(),
        )
        self.session.add(run)
        self.session.commit()
        self.session.add(RunClaim(run_id=run.id, worker_id="w0"))
        self.session.commit()
        RunExecutor(session=self.session, registry=registry, worker_id="w0", batch_size=100).execute(run.id)
        self.session.refresh(run)
        schemas = [a for c in dst.prepare_staging_table.call_args_list for a in [*c.args, *c.kwargs.values()]]
        schema = next((a for a in schemas if isinstance(a, SourceSchema)), None)
        return Ran(run=run, records=records, schema=schema)

    def ok(self) -> Ran:
        ran = self.run()
        assert ran.run.status == RunStatus.SUCCEEDED, ran.run.error_message
        return ran


def _ids(source, ran):
    return sorted(source.row_id(r.data) for r in ran.records)


# Cases -------------------------------------------------------------------------------------------


# The Python type a destination is handed for each canonical type: what its writer expects.
_TYPES: dict[str, Any] = {
    "smallint": int,
    "integer": int,
    "bigint": int,
    "numeric": Decimal,
    "real": float,
    "double precision": float,
    "boolean": bool,
    "text": str,
    "character varying": str,
    "date": date,
    "timestamp with time zone": datetime,
    "timestamp without time zone": datetime,
    "json": JsonText,
    "jsonb": JsonText,
    "uuid": str,
    "bytea": (bytes, memoryview),
    "time without time zone": time,
    # A value Python's type can't hold exactly (an interval, an infinite date) is the server's text.
    "interval": ServerText,
}


def test_what_a_read_hands_on_is_what_discover_said(source, session, tenant):
    stream = source.typed()
    ran = _Pipeline(session, tenant, source, stream, ReadStrategy.FULL_LOAD).ok()
    assert ran.schema is not None and len(ran.records) == 1
    [record] = ran.records
    # Every column discover named, and no other, each value of the Python type its canonical type
    # says, for the destinations' writers to take as it comes.
    assert set(record.data) == set(ran.schema.columns)
    for column, canonical in ran.schema.columns.items():
        value = record.data[column]
        if value is None:
            continue
        if canonical.endswith("[]"):
            assert isinstance(value, list), f"{column}: {canonical} read as {type(value).__name__}"
            continue
        base = re.sub(r"\(.*?\)", "", canonical).strip()  # timestamp(7) with time zone: SQL Server's seven digits
        assert base in _TYPES, f"{column}: {canonical} has no expected Python type here"
        assert isinstance(value, _TYPES[base]), f"{column}: {canonical} read as {type(value).__name__}"
        if base == "date":
            assert not isinstance(value, datetime), column
        if base == "uuid":
            uuid.UUID(value)
        if base == "timestamp with time zone":
            assert value.tzinfo is not None, column
        if base == "timestamp without time zone":
            assert value.tzinfo is None, column
        if base in ("json", "jsonb"):
            json.loads(value)


@pytest.mark.parametrize("write_mode", [WriteMode.MERGE, WriteMode.APPEND])
def test_an_incremental_read_reads_each_row_past_its_watermark(source, session, tenant, write_mode):
    nulls = _outcome("null_cursor", source) is not None
    rows: Rows = [(1, "a", 1), (2, "b", 2)] + ([(3, "c", None)] if nulls else [])
    stream = source.table(rows)
    pipeline = _Pipeline(session, tenant, source, stream, ReadStrategy.INCREMENTAL, write_mode)
    assert _ids(source, pipeline.ok()) == [r[0] for r in rows]

    again = _outcome("at_watermark", source)[write_mode.value]
    reread = [3] if nulls and _outcome("null_cursor", source) else []
    source.put(stream, [(4, "d", 3)])
    assert _ids(source, pipeline.ok()) == sorted(([2] if again else []) + reread + [4])
    # Nothing new: the rows at the watermark, and those with no cursor, as the rule says.
    assert _ids(source, pipeline.ok()) == sorted(([4] if again else []) + reread)


def test_a_capped_read_reads_every_row_once_and_ends(source, session, tenant):
    # Ties on the cursor across the cap: the rows of one `at` are one file to a folder of files.
    rows: Rows = [(1, "a", 1), (2, "b", 1), (3, "c", 1), (4, "d", 2), (5, "e", 2), (6, "f", 3)]
    stream = source.table(rows)
    pipeline = _Pipeline(session, tenant, source, stream, ReadStrategy.INCREMENTAL, cap=2)
    stops = _outcome("row_cap", source)
    if stops == "refused":
        ran = pipeline.run()
        assert ran.run.status == RunStatus.CONFIG_ERROR
        assert headline(ran.run.error_message) == source.kind().row_cap_problem(source.options or {})
        return
    read: list[int] = []
    for _ in range(len(rows) + 1):
        ran = pipeline.ok()
        ids = _ids(source, ran)
        if stops == "rows":
            assert len(ids) <= 2
        read += ids
        if "resume" not in (ran.run.checkpoint_data or {}):
            break
    else:
        pytest.fail("the capped read never ended")
    assert sorted(read) == [r[0] for r in rows]


def test_names_that_need_quoting_are_read(source, session, tenant):
    # A table and columns, the cursor among them, named with a space, a dot, quotes and a bracket:
    # every place a source writes a name into a query or a predicate quotes it.
    stream, put, cursor = source.odd()
    put(stream, [(1, "a", 1), (2, "b", 2)])
    [record] = [
        r
        for r in _Pipeline(session, tenant, source, stream, ReadStrategy.FULL_LOAD).ok().records
        if source.row_id(r.data) == 1
    ]
    assert {c: record.data[c] for c in ODD_COLUMNS} == dict.fromkeys(ODD_COLUMNS, "a")

    pipeline = _Pipeline(session, tenant, source, stream, ReadStrategy.INCREMENTAL, cursor=cursor)
    assert _ids(source, pipeline.ok()) == [1, 2]
    put(stream, [(3, "c", 3)])
    assert 3 in _ids(source, pipeline.ok())
    assert 1 not in _ids(source, pipeline.ok())


def test_a_change_read_delivers_inserts_updates_deletes_and_key_changes(source, session, tenant):
    changes = source.changes()
    if changes is None:
        # No change read: one asked for is refused as a configuration error, never a run that reads.
        stream = source.table([(1, "a", 1)])
        ran = _Pipeline(session, tenant, source, stream, ReadStrategy.CDC).run()
        assert ran.run.status == RunStatus.CONFIG_ERROR, ran.run.error_message
        assert ran.records == []
        return
    pipeline = _Pipeline(session, tenant, source, changes.stream, changes.strategy, config=changes.config)

    # What a destination holds after applying each record as it came: the first run's snapshot,
    # then the changes.
    held: dict = {}

    def apply(ran):
        for record in ran.records:
            if record.operation == Operation.TRUNCATE:
                held.clear()
            elif record.operation == Operation.DELETE:
                held.pop(source.row_id(record.data), None)
            else:
                held[source.row_id(record.data)] = record.data["name"]

    apply(pipeline.ok())
    assert held == {1: "a", 2: "b", 3: "c"}
    changes.apply()
    apply(pipeline.ok())
    if _outcome("change_deletes", source):
        assert held == changes.current() == {2: "bb", 4: "d", 5: "c"}
        return
    # No delete is heard of: the deleted row and the changed key's old row stay, and a pipeline
    # that asks for them to go is refused, never run.
    assert changes.current() == {2: "bb", 4: "d", 5: "c"}
    assert held == {1: "a", 2: "bb", 3: "c", 4: "d", 5: "c"}
    refused = _Pipeline(
        session, tenant, source, changes.stream, changes.strategy, delete_strategy=DeleteStrategy.HARD_DELETE
    ).run()
    assert refused.run.status == RunStatus.CONFIG_ERROR, refused.run.error_message
    assert refused.records == []


@pytest.mark.parametrize("cap", [None, 2], ids=["whole", "capped"])
def test_a_failed_reads_headline_carries_no_value(source, session, tenant, cap):
    # The error's headline goes out in alerts: never a value from a row (#257, #172, #337). A
    # watermark is one: here, one the cursor column can no longer take, as after its type changed.
    # A configuration error, since no retry changes it; capped, the read that orders and pages.
    stream = source.table([(1, "a", 1)])
    pipeline = _Pipeline(session, tenant, source, stream, ReadStrategy.INCREMENTAL, cap=cap)
    value = "-".join(["SECRET", "4711"])  # built, so a traceback's own source lines can't hold it
    session.add(
        PipelineRun(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            pipeline_id=pipeline.pipeline.id,
            status=RunStatus.SUCCEEDED,
            queued_at=datetime.now(timezone.utc) - timedelta(hours=1),
            checkpoint_data={"cursor_column": source.cursor, "cursor_value": value},
        )
    )
    session.commit()
    ran = pipeline.run()
    assert ran.run.status == RunStatus.CONFIG_ERROR, ran.run.error_message
    # Not in the stored traceback either, shown on the run's page: the driver's error isn't chained.
    assert value not in ran.run.error_message


def test_a_value_the_read_fails_on_stays_out_of_the_headline(source, session, tenant):
    # A row the source's own read can't take (a view's conversion; a row outside the sample that
    # typed its column): the error goes out in alerts, so it names where, never the value.
    value = "-".join(["SECRET", "4712"])
    made = source.unreadable(value)
    if made is None:
        return
    stream, options = made
    ran = _Pipeline(session, tenant, source, stream, ReadStrategy.FULL_LOAD, options=options).run()
    assert ran.run.status == RunStatus.CONFIG_ERROR, ran.run.error_message
    # Not in the stored traceback either, shown on the run's page: the driver's error isn't chained.
    assert value not in ran.run.error_message


def test_cancel_from_another_thread_stops_a_read(source):
    # What the heartbeat does to a run past its time limit or whose claim is gone (on_lost): the
    # read fails rather than finishing, and the connector closes after it.
    from ferryman.connectors.validation import checked_read_options

    rows: Rows = [(i, f"n{i}", i) for i in range(1, 6)]
    stream = source.table(rows)
    options = checked_read_options(source.kind, {"options": source.options} if source.options else None)
    connector = source.kind(read_options=options)
    connector.connect(source.config)
    try:
        connector.discover(stream)
        if _outcome("cancel", source) == "batch":
            connector.cancel()
            with pytest.raises(RuntimeError, match="canceled"):
                next(iter(connector.extract(stream, None)))
            return
        read: list = []
        failed: list = []

        def run():
            try:
                read.extend(connector.extract(stream, None))
            except Exception as exc:
                failed.append(exc)

        release, blocked = source.stall(stream)
        thread = threading.Thread(target=run)
        try:
            thread.start()
            # Canceled only once the read waits in the source: a cancel before any call is active
            # stops nothing, and the read would finish once released.
            assert blocked(10), "the read never reached the stall"
            connector.cancel()
        finally:
            release()
        thread.join(15)
        assert not thread.is_alive(), "the read went on after cancel"
        assert failed and len(read) < len(rows), (failed, len(read))
    finally:
        connector.close()


def test_every_source_is_in_this_suite():
    from ferryman.connectors.registry import get_registry

    # A new source gets an adapter above, and its row in OUTCOMES where it differs.
    covered = {
        "postgres": ["postgres"],
        "azuresql": ["azuresql"],
        "mysql": ["mysql"],
        "azureblob": ["delta", "files"],
        "azurecosmos": ["cosmos"],
        "s3": ["s3files"],
    }
    assert set(get_registry().list_sources()) == set(covered)
    assert sorted(a for names in covered.values() for a in names) == sorted(ADAPTERS)
    for case, outcomes in OUTCOMES.items():
        assert set(outcomes) == set(ADAPTERS), case
