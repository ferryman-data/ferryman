# What every destination must do (#434): each case runs against every destination, through an
# adapter that connects one and reads its table back. A new destination is not done until it
# passes, or `OUTCOMES` names how it differs and why: that table is the honest comparison, and
# docs/site/limits.md says the same. The per-connector test files stay beside this one; a case
# moves here only when it holds for every destination.
import json
import math
import re
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from ferryman.alerts import headline
from ferryman.connectors.base import BaseDestination, JsonText, SourceSchema
from ferryman.connectors.validation import curated_columns
from ferryman.enums import DeleteStrategy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Record

STAGING = "_dr_staging_contract"
PK = ["id"]
SCHEMA = SourceSchema(stream="t", columns={"id": "integer", "name": "text"})


@dataclass
class Target:
    name: str
    kind: type[BaseDestination]
    connect: Any  # () -> a connected destination
    rows: Any  # (table, columns) -> rows as tuples, sorted
    columns: Any  # (table) -> the table's column names
    marked: Any  # (table) -> ids of the rows marked deleted
    stamp: Any  # (table, id) -> the row's _extracted_at, comparable
    staging_tables: Any  # () -> names of staging tables left in the database
    abandon: Any  # () -> leaves STAGING as a run that died would, held by nothing
    text: Any  # (table, column) -> its values as the database renders them, as text, sorted
    stall: Any  # (table) -> (release, blocked): a write to the final table waits for a lock until released; or None


# Where a destination differs, on purpose: case -> (outcome, why). Read by the cases below.
OUTCOMES: dict[str, dict[str, tuple[Any, str]]] = {
    # What cancel() from another thread stops: the statement a merge waits in, rolled back, or the
    # write before its next staged batch.
    "cancel": {
        "postgres": ("call", "libpq's cancel fails the waiting statement, and its transaction rolls back"),
        "azuresql": ("call", "SQLCancel on the statement; its transaction rolls back"),
        "delta": ("staging", "a merge or rewrite under way can't be interrupted: seen before each staged batch"),
        "snowflake": ("call", "SYSTEM$CANCEL_ALL_QUERIES fails the waiting statement, and its transaction rolls back"),
    },
    # What a run that died leaves of its staging: a table a later run's cleanup removes, or nothing.
    "stale_staging": {
        "postgres": ("cleaned", "a staging table no session holds is dropped by the next cleanup"),
        "azuresql": ("cleaned", "as on Postgres, its app lock gone with the session"),
        "delta": ("cleaned", "a staging directory whose flock it can take is removed"),
        "snowflake": ("none", "staging is a temporary table and stage, gone with the session that made them"),
    },
    # Keys differing only in case or in trailing spaces: how many rows `a`, `A` and `a ` make.
    "keys": {
        "postgres": (3, "text keys compare exactly"),
        "azuresql": (2, "SQL Server's = ignores trailing spaces, whatever the collation: `a` and `a ` are one key"),
        "delta": (3, "keys compare exactly"),
        "snowflake": (3, "text compares exactly, case and trailing spaces included (measured)"),
    },
    # integer to bigint: the column's change, where the destination's types tell them apart.
    "bigint": {
        "postgres": (["widened"], "integer to bigint"),
        "azuresql": (["widened"], "int to bigint"),
        "delta": (["widened"], "integer to long"),
        "snowflake": ([], "every integer type is NUMBER(38,0): nothing to widen"),
    },
    # NaN and the infinities in a double precision column.
    "special_floats": {
        "postgres": ("kept", "double precision holds them"),
        "azuresql": ("refused", "SQL Server's float holds no NaN or infinity: a configuration error naming the column"),
        "delta": ("kept", "a double holds them"),
        "snowflake": ("kept", "FLOAT holds them"),
    },
    # U+0000 in text.
    "nul": {
        "postgres": ("ab", "Postgres text can't hold U+0000: it is dropped, as the rule says"),
        "azuresql": ("a\x00b", "nvarchar holds it"),
        "delta": ("a\x00b", "a string holds it"),
        "snowflake": ("a\x00b", "VARCHAR holds it (measured)"),
    },
}


def _until(check, timeout=10.0) -> bool:
    # Polls check() until it holds or the time is up: a thread has reached a wait no event marks.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return False


def _outcome(case: str, target: Target):
    return OUTCOMES[case][target.name][0]


def _rec(data, operation=None):
    return Record(stream="t", data=data, extracted_at=datetime.now(timezone.utc), operation=operation)


def _load(
    target,
    records,
    schema=SCHEMA,
    write_mode=WriteMode.MERGE,
    delete=DeleteStrategy.IGNORE,
    table="t",
    lineage=(),
    run_id=None,
):
    # As the executor makes it: with which of Ferryman's columns this pipeline writes, and the run.
    dest = target.connect(
        curated_columns=curated_columns(SimpleNamespace(delete_strategy=delete, lineage_columns=list(lineage))),
        run_id=str(run_id) if run_id is not None else None,
    )
    try:
        changes = dest.prepare_staging_table(STAGING, table, schema, PK)
        dest.write_staging(STAGING, iter(records))
        result = dest.merge_to_final(STAGING, table, PK, write_mode, delete, refill=changes.refill)
    finally:
        dest.close()
    return result, changes


# Adapters ------------------------------------------------------------------------------------------


def _left_by_a_closed_run(connect):
    # A SQL destination's run leaves its staging table when it fails before dropping it; closing
    # lets its lock go, so no run holds it.
    dest = connect()
    try:
        dest.prepare_staging_table(STAGING, "t", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "a"})]))
    finally:
        dest.close()


def _postgres(request) -> Target:
    import psycopg2

    from ferryman.connectors.destinations.postgres import PostgresDestination

    config = request.getfixturevalue("pg_config")

    def query(sql, *params):
        conn = psycopg2.connect(**config)
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchall()
        finally:
            conn.close()

    def connect(**settings):
        dest = PostgresDestination(**settings)
        dest.connect(config)
        return dest

    def ident(name):
        return '"' + name.replace('"', '""') + '"'

    def stall(table):
        # Another session holds the table: a write waits for its lock, seen as one not granted.
        conn = psycopg2.connect(**config)
        conn.cursor().execute(f"LOCK TABLE public.{ident(table)} IN ACCESS EXCLUSIVE MODE")

        def release():
            conn.rollback()
            conn.close()

        def waiting():
            [(n,)] = query(
                "SELECT count(*) FROM pg_locks WHERE NOT granted AND relation = %s::regclass", f"public.{ident(table)}"
            )
            return n > 0

        return release, lambda timeout: _until(waiting, timeout)

    return Target(
        name="postgres",
        kind=PostgresDestination,
        connect=connect,
        text=lambda table, col: sorted(r[0] for r in query(f"SELECT {ident(col)}::text FROM public.{ident(table)}")),
        rows=lambda table, cols: sorted(
            query(f"SELECT {', '.join(ident(c) for c in cols)} FROM public.{ident(table)}")
        ),
        columns=lambda table: {
            r[0]
            for r in query(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s",
                table,
            )
        },
        marked=lambda table: {
            r[0] for r in query(f"SELECT id FROM public.{ident(table)} WHERE _deleted_at IS NOT NULL")
        },
        stamp=lambda table, rid: query(f"SELECT _extracted_at FROM public.{ident(table)} WHERE id = %s", rid)[0][0],
        abandon=lambda: _left_by_a_closed_run(connect),
        stall=stall,
        staging_tables=lambda: {
            r[0]
            for r in query(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
                "AND table_name LIKE '\\_dr\\_staging\\_%%'"
            )
        },
    )


def _azuresql(request) -> Target:
    # The fixture first: without the ODBC driver it skips (the engine job), where importing
    # pyodbc first failed every case; the azure-sql job runs them.
    base = request.getfixturevalue("mssql_config")
    import pyodbc

    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
    from ferryman.connectors.sqlserver import _SQL_SS_TIMESTAMPOFFSET, _datetimeoffset

    schema = f"c_{uuid.uuid4().hex[:12]}"

    def open_(autocommit=True):
        conn = pyodbc.connect(
            "DRIVER={ODBC Driver 18 for SQL Server};"
            f"SERVER={base['server']},{base['port']};DATABASE={base['database']};"
            f"UID={base['user']};PWD={{{base['password']}}};Encrypt=no;TrustServerCertificate=yes;",
            autocommit=autocommit,
        )
        # As the engine's own connections read it: pyodbc has no decoder for datetimeoffset, and
        # fails the whole fetch, which `query` below takes for a statement with no rows.
        conn.add_output_converter(_SQL_SS_TIMESTAMPOFFSET, _datetimeoffset)
        return conn

    def query(sql, *params):
        conn = open_()
        try:
            cur = conn.cursor()
            cur.execute(sql, *params)
            try:
                return [tuple(r) for r in cur.fetchall()]
            except pyodbc.ProgrammingError:
                return []
        finally:
            conn.close()

    query(f"CREATE SCHEMA {schema}")
    config = {**base, "schema": schema}

    def connect(**settings):
        dest = AzureSqlDestination(**settings)
        dest.connect(config)
        return dest

    def ident(name):
        return "[" + name.replace("]", "]]") + "]"

    def stall(table):
        # Another session holds the table: a write waits for its lock, seen as a request it blocks.
        conn = open_(autocommit=False)
        holder = conn.cursor().execute("SELECT @@SPID").fetchone()[0]
        conn.cursor().execute(f"SELECT TOP 1 1 FROM {schema}.{ident(table)} WITH (TABLOCKX, HOLDLOCK)").fetchall()

        def release():
            conn.rollback()
            conn.close()

        def waiting():
            [(n,)] = query("SELECT COUNT(*) FROM sys.dm_exec_requests WHERE blocking_session_id = ?", holder)
            return n > 0

        return release, lambda timeout: _until(waiting, timeout)

    return Target(
        name="azuresql",
        kind=AzureSqlDestination,
        connect=connect,
        # Style 121 keeps a time's every digit; pyodbc reads datetime2 to microseconds only.
        text=lambda table, col: sorted(
            r[0] for r in query(f"SELECT CONVERT(nvarchar(80), {ident(col)}, 121) FROM {schema}.{ident(table)}")
        ),
        rows=lambda table, cols: sorted(
            query(f"SELECT {', '.join(ident(c) for c in cols)} FROM {schema}.{ident(table)}")
        ),
        columns=lambda table: {
            r[0]
            for r in query("SELECT c.name FROM sys.columns c WHERE c.object_id = OBJECT_ID(?)", f"{schema}.{table}")
        },
        marked=lambda table: {
            r[0] for r in query(f"SELECT id FROM {schema}.{ident(table)} WHERE _deleted_at IS NOT NULL")
        },
        # pyodbc has no type for datetimeoffset: as ISO text in UTC, which sorts as the time does.
        stamp=lambda table, rid: query(
            f"SELECT CONVERT(varchar(40), SWITCHOFFSET(_extracted_at, '+00:00'), 126) FROM {schema}.{ident(table)} "
            "WHERE id = ?",
            rid,
        )[0][0],
        abandon=lambda: _left_by_a_closed_run(connect),
        stall=stall,
        staging_tables=lambda: {
            r[0]
            for r in query(
                "SELECT t.name FROM sys.tables t WHERE SCHEMA_NAME(t.schema_id) = ? AND t.name LIKE '\\_dr\\_staging\\_%' "
                "ESCAPE '\\'",
                schema,
            )
        },
    )


def _delta(request) -> Target:
    from deltalake import DeltaTable

    from ferryman.connectors.destinations.azure_blob import AzureBlobDestination

    lake = request.getfixturevalue("lake")

    def connect(**settings):
        dest = AzureBlobDestination(**settings)
        dest._account, dest._sas, dest._container = "acct", lake.sas, "data"
        dest._service = lake.storage
        return dest

    def table_rows(table):
        return DeltaTable(lake.uri(table), storage_options=lake.options).to_pyarrow_table().to_pylist()

    def stagings():
        # Delta stages on the worker's disk under the temp directory, never in the account: a
        # directory per run, named for its staging table.
        import tempfile
        from pathlib import Path

        from ferryman.connectors.delta_destination import _STAGING_ROOT

        root = Path(tempfile.gettempdir()) / _STAGING_ROOT
        return {STAGING for p in root.glob(f"{STAGING}[-~]*")} if root.exists() else set()

    def abandon():
        # A run's close() removes its stage; one whose process died leaves the directory, unlocked.
        import tempfile
        from pathlib import Path

        from ferryman.connectors.delta_destination import _STAGING_ROOT

        (Path(tempfile.gettempdir()) / _STAGING_ROOT / f"{STAGING}-crashed").mkdir(parents=True, exist_ok=True)

    return Target(
        name="delta",
        kind=AzureBlobDestination,
        connect=connect,
        text=lambda table, col: sorted(str(r[col]) for r in table_rows(table)),
        rows=lambda table, cols: sorted(tuple(r[c] for c in cols) for r in table_rows(table)),
        columns=lambda table: set(DeltaTable(lake.uri(table), storage_options=lake.options).schema().to_arrow().names),
        marked=lambda table: {r["id"] for r in table_rows(table) if r["_deleted_at"] is not None},
        stamp=lambda table, rid: next(r["_extracted_at"] for r in table_rows(table) if r["id"] == rid),
        abandon=abandon,
        stall=None,
        staging_tables=stagings,
    )


def _snowflake(request) -> Target:
    # Run as in the source: the cases name their columns as they write them. Upper snake case has
    # its own tests in test_snowflake_destination.py.
    config = request.getfixturevalue("snowflake_config")
    from ferryman.connectors.destinations.snowflake import SnowflakeDestination

    schema = config["schema"]

    def connect(**settings):
        dest = SnowflakeDestination(target_options={"names": "as_source"}, **settings)
        dest.connect(config)
        return dest

    reader = connect()
    request.addfinalizer(reader.close)
    # Every time with its nine digits and its offset, as the cases parse them.
    reader._run("ALTER SESSION SET TIMESTAMP_NTZ_OUTPUT_FORMAT = 'YYYY-MM-DD HH24:MI:SS.FF9'")
    reader._run("ALTER SESSION SET TIMESTAMP_TZ_OUTPUT_FORMAT = 'YYYY-MM-DD HH24:MI:SS.FF9 TZH:TZM'")

    def ident(name):
        return '"' + name.replace('"', '""') + '"'

    def table_of(table):
        return f"{ident(schema)}.{ident(table)}"

    def query(sql, *params):
        return [tuple(r) for r in reader._rows(sql, params or None)]

    def text(table, col):
        # A fraction's trailing zeros are the format's, not the value's: .999999500 is .9999995.
        rendered = (r[0] for r in query(f"SELECT TO_VARCHAR({ident(col)}) FROM {table_of(table)}"))
        return sorted(re.sub(r"(\.\d*?)0+(?=\s|$)", r"\1", v) if v is not None else v for v in rendered)

    def stall(table):
        # Another session holds the table in an open transaction: a write waits for its lock, seen
        # in SHOW LOCKS as a lock WAITING (the user's own sessions: IN ACCOUNT needs MONITOR).
        holder = connect()
        holder._run("BEGIN")
        holder._run(f"UPDATE {table_of(table)} SET {ident('name')} = {ident('name')}")

        def release():
            try:
                holder._run("ROLLBACK")
            finally:
                holder.close()

        def waiting():
            return any(r[4] == "WAITING" for r in query("SHOW LOCKS"))

        return release, lambda timeout: _until(waiting, timeout)

    def abandon():
        # A run that dies takes its session, and with it the temporary table and stage it staged in.
        dest = connect()
        try:
            dest.prepare_staging_table(STAGING, "t", SCHEMA, PK)
            dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "a"})]))
            assert STAGING in {r[1] for r in dest._rows(f"SHOW TABLES LIKE '{STAGING}' IN SCHEMA {ident(schema)}")}
        finally:
            dest.close()

    return Target(
        name="snowflake",
        kind=SnowflakeDestination,
        connect=connect,
        text=text,
        rows=lambda table, cols: sorted(query(f"SELECT {', '.join(ident(c) for c in cols)} FROM {table_of(table)}")),
        columns=lambda table: {r[0] for r in query(f"DESC TABLE {table_of(table)}")},
        marked=lambda table: {
            r[0] for r in query(f'SELECT "id" FROM {table_of(table)} WHERE "_deleted_at" IS NOT NULL')
        },
        stamp=lambda table, rid: query(f'SELECT "_extracted_at" FROM {table_of(table)} WHERE "id" = %s', rid)[0][0],
        abandon=abandon,
        stall=stall,
        staging_tables=lambda: {
            r[1] for r in query(f"SHOW TABLES LIKE '\\_dr\\_staging\\_%' IN SCHEMA {ident(schema)}")
        },
    )


@pytest.fixture(params=["postgres", "azuresql", "delta", "snowflake"])
def target(request) -> Target:
    adapters = {"postgres": _postgres, "azuresql": _azuresql, "delta": _delta, "snowflake": _snowflake}
    return adapters[request.param](request)


# Writes dedup on the key --------------------------------------------------------------------------


def test_a_merge_written_twice_leaves_one_row_per_key(target):
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})])
    result, _ = _load(target, [_rec({"id": 2, "name": "bb"}), _rec({"id": 3, "name": "c"})])
    assert target.rows("t", ["id", "name"]) == [(1, "a"), (2, "bb"), (3, "c")]
    assert (result.records_inserted, result.records_updated) == (1, 1)


def test_the_newest_row_of_a_key_in_one_batch_is_kept(target):
    _load(target, [_rec({"id": 1, "name": "first"}), _rec({"id": 1, "name": "last"})])
    assert target.rows("t", ["id", "name"]) == [(1, "last")]


@pytest.mark.parametrize("mode", [WriteMode.APPEND, WriteMode.MERGE])
def test_a_retried_write_duplicates_nothing(target, mode):
    batch = [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})]
    _load(target, batch, write_mode=mode)
    result, _ = _load(target, batch, write_mode=mode)
    assert target.rows("t", ["id", "name"]) == [(1, "a"), (2, "b")]
    assert result.records_inserted == 0


def test_replace_leaves_only_the_rows_written(target):
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], write_mode=WriteMode.REPLACE)
    _load(target, [_rec({"id": 3, "name": "c"})], write_mode=WriteMode.REPLACE)
    assert target.rows("t", ["id", "name"]) == [(3, "c")]


def test_a_row_read_again_unchanged_is_not_written(target):
    _load(target, [_rec({"id": 1, "name": "a"})])
    before = target.stamp("t", 1)
    result, _ = _load(target, [_rec({"id": 1, "name": "a"})])
    assert (result.records_updated, result.records_skipped) == (0, 1)
    assert target.stamp("t", 1) == before


def test_keys_differing_only_in_case_or_trailing_spaces_have_one_documented_outcome(target):
    schema = SourceSchema(stream="t", columns={"id": "text", "name": "text"})
    _load(
        target,
        [_rec({"id": "a", "name": "1"}), _rec({"id": "A", "name": "2"}), _rec({"id": "a ", "name": "3"})],
        schema,
    )
    assert len(target.rows("t", ["id"])) == _outcome("keys", target)


# Deletes -------------------------------------------------------------------------------------------


def test_hard_delete_removes_the_rows_a_full_read_no_longer_has(target):
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], delete=DeleteStrategy.HARD_DELETE)
    _load(target, [_rec({"id": 2, "name": "b"})], delete=DeleteStrategy.HARD_DELETE)
    assert target.rows("t", ["id"]) == [(2,)]


def test_soft_delete_marks_a_missing_row_and_clears_the_mark_when_it_comes_back(target):
    soft = DeleteStrategy.SOFT_DELETE
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], delete=soft)
    _load(target, [_rec({"id": 2, "name": "b"})], delete=soft)
    assert target.marked("t") == {1}
    assert target.rows("t", ["id"]) == [(1,), (2,)]
    result, _ = _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], delete=soft)
    assert target.marked("t") == set()
    assert result.records_updated == 1


@pytest.mark.parametrize("delete", [DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE])
def test_an_empty_full_read_onto_a_table_with_rows_is_refused_and_retried(target, delete):
    _load(target, [_rec({"id": 1, "name": "a"})], delete=delete)
    with pytest.raises(Exception) as refused:
        _load(target, [], delete=delete)
    assert not isinstance(refused.value, PipelineConfigError)
    assert target.rows("t", ["id"]) == [(1,)]
    if delete == DeleteStrategy.SOFT_DELETE:
        assert target.marked("t") == set()


# The table follows the source -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("delete", "curated"),
    [
        (DeleteStrategy.IGNORE, {"_extracted_at"}),
        (DeleteStrategy.HARD_DELETE, {"_extracted_at"}),
        (DeleteStrategy.SOFT_DELETE, {"_extracted_at", "_deleted_at"}),
    ],
)
def test_the_final_table_holds_the_business_columns_and_the_curated_ones_its_pipeline_writes(target, delete, curated):
    # #450: _deleted_at only where a pipeline soft-deletes; elsewhere it was always NULL.
    _load(target, [_rec({"id": 1, "name": "a"})], delete=delete)
    assert target.columns("t") == {"id", "name"} | curated


def test_a_pipeline_switched_to_soft_delete_adds_the_column_and_marks_from_then_on(target):
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})])
    assert "_deleted_at" not in target.columns("t")
    _, changes = _load(target, [_rec({"id": 2, "name": "b"})], delete=DeleteStrategy.SOFT_DELETE)
    assert "_deleted_at" in target.columns("t")
    # Ferryman's own column: neither the source's change nor a column it no longer has.
    assert changes.changes == []
    assert "_deleted_at" not in changes.not_in_source
    assert target.marked("t") == {1}


def test_a_table_that_has_deleted_at_keeps_it_and_its_marks_when_its_pipeline_stops_soft_deleting(target):
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], delete=DeleteStrategy.SOFT_DELETE)
    _load(target, [_rec({"id": 2, "name": "b"})], delete=DeleteStrategy.SOFT_DELETE)
    _, changes = _load(target, [_rec({"id": 2, "name": "c"}), _rec({"id": 3, "name": "d"})])
    assert "_deleted_at" in target.columns("t")
    assert "_deleted_at" not in changes.not_in_source
    # Nothing writes it any more: the old mark stays, and a new row has none.
    assert target.marked("t") == {1}
    assert target.rows("t", ["id", "name"]) == [(1, "a"), (2, "c"), (3, "d")]


def test_a_column_the_source_gains_is_added_and_empty_in_the_rows_already_there(target):
    _load(target, [_rec({"id": 1, "name": "a"})])
    wider = SourceSchema(stream="t", columns={"id": "integer", "name": "text", "city": "text"})
    _, changes = _load(target, [_rec({"id": 2, "name": "b", "city": "Oslo"})], wider)
    assert {"column": "city", "change": "added"}.items() <= next(
        c for c in changes.changes if c["column"] == "city"
    ).items()
    assert target.rows("t", ["id", "city"]) == [(1, None), (2, "Oslo")]


def test_a_widened_source_type_widens_the_column(target):
    small = SourceSchema(stream="t", columns={"id": "integer", "n": "integer"})
    _load(target, [_rec({"id": 1, "n": 1})], small)
    big = SourceSchema(stream="t", columns={"id": "integer", "n": "bigint"})
    _, changes = _load(target, [_rec({"id": 2, "n": 2**40})], big)
    assert [c["change"] for c in changes.changes if c["column"] == "n"] == _outcome("bigint", target)
    assert target.rows("t", ["id", "n"]) == [(1, 1), (2, 2**40)]


def test_a_column_the_source_loses_is_kept_and_named(target):
    _load(target, [_rec({"id": 1, "name": "a"})])
    _, changes = _load(target, [_rec({"id": 2})], SourceSchema(stream="t", columns={"id": "integer"}))
    assert "name" in changes.not_in_source
    assert target.rows("t", ["id", "name"]) == [(1, "a"), (2, None)]


# Lineage columns (#451) ----------------------------------------------------------------------------


LINEAGE = ("run_id", "first_seen_at")


def _lineage(target, table="t"):
    # id -> (_run_id, _first_seen_at), the run id as lower-case text whatever type holds it.
    return {
        i: (None if run is None else str(run).lower(), seen)
        for i, run, seen in target.rows(table, ["id", "_run_id", "_first_seen_at"])
    }


@pytest.mark.parametrize("lineage", [(), ("run_id",), ("first_seen_at",), LINEAGE])
def test_a_lineage_column_is_in_the_table_only_when_its_pipeline_chose_it(target, lineage):
    _load(target, [_rec({"id": 1, "name": "a"})], lineage=lineage)
    chosen = {f"_{c}" for c in lineage}
    assert target.columns("t") == {"id", "name", "_extracted_at"} | chosen


def test_run_id_is_the_run_that_last_wrote_the_row_and_first_seen_at_never_moves(target):
    first, second, third = (str(uuid.uuid4()) for _ in range(3))
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], lineage=LINEAGE, run_id=first)
    before = _lineage(target)
    assert {i: run for i, (run, _) in before.items()} == {1: first, 2: first}
    assert all(seen is not None for _, seen in before.values())

    # 1 changes, 2 is read again unchanged: only 1 takes the run, and neither's first time moves.
    _load(
        target,
        [_rec({"id": 1, "name": "A"}), _rec({"id": 2, "name": "b"}), _rec({"id": 3, "name": "c"})],
        lineage=LINEAGE,
        run_id=second,
    )
    after = _lineage(target)
    assert {i: run for i, (run, _) in after.items()} == {1: second, 2: first, 3: second}
    assert after[1][1] == before[1][1] and after[2][1] == before[2][1]
    assert after[3][1] is not None

    # Under a soft delete, the mark leaves both alone, and a row brought back keeps its first time.
    soft = DeleteStrategy.SOFT_DELETE
    _load(
        target, [_rec({"id": 2, "name": "b"}), _rec({"id": 3, "name": "c"})], delete=soft, lineage=LINEAGE, run_id=third
    )
    assert target.marked("t") == {1}
    assert _lineage(target)[1] == after[1]
    _load(
        target,
        [_rec({"id": 1, "name": "A2"}), _rec({"id": 2, "name": "b"}), _rec({"id": 3, "name": "c"})],
        delete=soft,
        lineage=LINEAGE,
        run_id=third,
    )
    assert target.marked("t") == set()
    assert _lineage(target)[1] == (third, before[1][1])


def test_a_lineage_column_turned_on_later_is_empty_in_the_rows_already_there(target):
    _load(target, [_rec({"id": 1, "name": "a"})])
    run = str(uuid.uuid4())
    _load(target, [_rec({"id": 1, "name": "a"}), _rec({"id": 2, "name": "b"})], lineage=LINEAGE, run_id=run)
    rows = _lineage(target)
    # Row 1 was read unchanged: nothing wrote it, so neither column has a value for it.
    assert rows[1] == (None, None)
    assert rows[2][0] == run and rows[2][1] is not None


def test_a_lineage_column_turned_off_is_kept_unwritten_and_reported(target):
    run = str(uuid.uuid4())
    _load(target, [_rec({"id": 1, "name": "a"})], lineage=LINEAGE, run_id=run)
    _, changes = _load(target, [_rec({"id": 1, "name": "A"}), _rec({"id": 2, "name": "b"})], run_id=str(uuid.uuid4()))
    assert {"_run_id", "_first_seen_at"} <= target.columns("t")
    assert sorted(changes.not_written) == ["_first_seen_at", "_run_id"]
    assert changes.not_in_source == []
    rows = _lineage(target)
    assert rows[1][0] == run
    assert rows[2] == (None, None)


def test_deleted_at_left_by_soft_deleting_is_reported_as_not_written(target):
    _load(target, [_rec({"id": 1, "name": "a"})], delete=DeleteStrategy.SOFT_DELETE)
    _, changes = _load(target, [_rec({"id": 1, "name": "a"})])
    assert changes.not_written == ["_deleted_at"]


@pytest.mark.parametrize("column", ["_run_id", "_first_seen_at"])
def test_a_source_column_named_as_a_lineage_column_is_refused_only_while_it_is_written(target, column):
    schema = SourceSchema(stream="t", columns={"id": "integer", column: "text"})
    _load(target, [_rec({"id": 1, column: "x"})], schema)
    assert target.rows("t", ["id", column]) == [(1, "x")]
    with pytest.raises(PipelineConfigError):
        _load(target, [_rec({"id": 1, column: "x"})], schema, lineage=(column.removeprefix("_"),))


@pytest.mark.parametrize("column", ["_run_id", "_first_seen_at"])
def test_a_lineage_column_turned_on_over_a_column_of_another_type_is_refused(target, column):
    # #455: the source's own column of that name, copied while lineage was off, stays in the table
    # when it leaves the source. Turning the lineage column on wrote run ids or times into it.
    owned = SourceSchema(stream="t", columns={"id": "integer", column: "integer"})
    _load(target, [_rec({"id": 1, column: 7})], owned)
    plain = SourceSchema(stream="t", columns={"id": "integer"})
    with pytest.raises(PipelineConfigError, match=column) as refused:
        _load(target, [_rec({"id": 2})], plain, lineage=(column.removeprefix("_"),), run_id=str(uuid.uuid4()))
    assert "lineage" in str(refused.value)
    # The user's column and its values are as they were, and the pipeline runs again without it.
    _load(target, [_rec({"id": 2})], plain)
    assert target.rows("t", ["id", column]) == [(1, 7), (2, None)]


def test_a_source_column_named_run_id_that_leaves_the_source_lets_go_of_its_not_null(target):
    # Review of #453: with lineage off, _run_id can be the source's own, NOT NULL there. Exempted as
    # one of Ferryman's columns, it kept NOT NULL after leaving the source, and every insert failed.
    owned = SourceSchema(stream="t", columns={"id": "integer", "_run_id": "text"}, not_null={"_run_id"})
    _load(target, [_rec({"id": 1, "_run_id": "theirs"})], owned)
    _load(target, [_rec({"id": 2})], SourceSchema(stream="t", columns={"id": "integer"}))
    assert target.rows("t", ["id", "_run_id"]) == [(1, "theirs"), (2, None)]


@pytest.mark.parametrize("column", ["_dr_seq", "_extracted_at", "_deleted_at"])
def test_a_source_column_with_a_name_ferryman_keeps_for_itself_is_a_configuration_error(target, column):
    schema = SourceSchema(stream="t", columns={"id": "integer", column: "text"})
    with pytest.raises(PipelineConfigError):
        _load(target, [_rec({"id": 1, column: "x"})], schema)


def test_names_that_need_quoting_are_written_as_named(target):
    names = ["Mixed Case", "dot.ted", 'quo"te']
    schema = SourceSchema(stream="t", columns={"id": "integer", **dict.fromkeys(names, "text")})
    _load(target, [_rec({"id": 1, **{n: n for n in names}})], schema, table="Odd.Table-1")
    assert target.rows("Odd.Table-1", ["id", *names]) == [(1, *names)]


def _longest(target, letter: str) -> str:
    # A name at the destination's limit, made of characters wider than one unit, so a limit counted
    # in the wrong units cuts it: Postgres counts UTF-8 bytes (é is two), SQL Server UTF-16 units
    # (an emoji is two). A destination with none (Delta: its folder rule, ASCII up to 1,024
    # characters, is the table's) takes a long one.
    kind = target.kind
    if kind.max_name_bytes:
        name = "é" * ((kind.max_name_bytes - 1) // 2)
        name += letter * (kind.max_name_bytes - len(name.encode()))
        assert len(name.encode()) == kind.max_name_bytes
        return name
    if kind.max_name_chars:
        name = "\U0001f600" + letter * (kind.max_name_chars - 2)
        assert len(name.encode("utf-16-le")) // 2 == kind.max_name_chars
        return name
    return letter * 200


def test_names_at_the_length_limit_are_written_whole(target):
    # A table and a column named at the limit that pre-flight enforces (validation.check_name_lengths):
    # written and found again whole, the names a destination derives from them (its key's index, its
    # staging) included, on a second run as on the first.
    table, column = _longest(target, "t"), _longest(target, "c")
    schema = SourceSchema(stream="t", columns={"id": "integer", column: "text"})
    _load(target, [_rec({"id": 1, column: "x"})], schema, table=table)
    _load(target, [_rec({"id": 1, column: "y"}), _rec({"id": 2, column: "z"})], schema, table=table)
    assert column in target.columns(table)
    assert target.rows(table, ["id", column]) == [(1, "y"), (2, "z")]


# Values ---------------------------------------------------------------------------------------------


def test_text_keeps_the_empty_string_apart_from_null_and_characters_outside_the_basic_plane(target):
    _load(target, [_rec({"id": 1, "name": ""}), _rec({"id": 2, "name": None}), _rec({"id": 3, "name": "a\U0001f600b"})])
    assert target.rows("t", ["id", "name"]) == [(1, ""), (2, None), (3, "a\U0001f600b")]


def _written_or_refused(target, case, column, pg_type, value):
    # Writes one value; returns it as read back, or "refused" when the destination refused it as
    # configuration. Never anything else: a value silently changed fails the case that reads it.
    schema = SourceSchema(stream="t", columns={"id": "integer", column: pg_type})
    try:
        _load(target, [_rec({"id": 1, column: value})], schema)
    except PipelineConfigError as refused:
        assert headline(str(refused)), case
        return "refused"
    [(stored,)] = target.rows("t", [column])
    return stored


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")], ids=["nan", "inf", "-inf"])
def test_a_float_that_isnt_a_number_is_kept_or_refused(target, value):
    stored = _written_or_refused(target, "special_floats", "f", "double precision", value)
    if _outcome("special_floats", target) == "refused":
        assert stored == "refused"
    elif math.isnan(value):
        assert math.isnan(stored)
    else:
        assert stored == value


def test_a_timestamp_with_a_zone_keeps_its_instant_and_microseconds(target):
    value = datetime(2024, 1, 2, 3, 4, 5, 123456, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    schema = SourceSchema(stream="t", columns={"id": "integer", "at": "timestamp with time zone"})
    _load(target, [_rec({"id": 1, "at": value})], schema)
    [stored] = target.text("t", "at")
    assert _instant(stored) == value


def test_json_keeps_its_document(target):
    document = '{"a": 1, "b": [true, null], "c": {"d": "x\\u00e9"}}'
    stored = _written_or_refused(target, "json", "doc", "jsonb", JsonText(document))
    assert _as_json(stored) == json.loads(document)


def test_an_array_keeps_its_elements(target):
    stored = _written_or_refused(target, "arrays", "xs", "integer[]", [1, None, 3])
    assert _as_json(stored) == [1, None, 3]


def test_binary_keeps_every_byte(target):
    value = bytes([0, 255, 16, 0])
    stored = _written_or_refused(target, "binary", "b", "bytea", value)
    assert bytes(stored) == value


def test_a_nul_character_has_one_documented_outcome(target):
    stored = _written_or_refused(target, "nul", "name", "text", "a\x00b")
    assert stored == _outcome("nul", target)


def _instant(text: str) -> datetime:
    # A zoned timestamp as each database renders it, as an instant: Postgres "+05:30" or "+00",
    # SQL Server style 121 with seven digits and a space before the offset, Delta's UTC datetime,
    # Snowflake's "Z" for a zero offset (measured: its TZH:TZM renders UTC so).
    text = re.sub(r"\s*Z$", "+00:00", text.replace("T", " "))
    date_part, _, rest = text.partition(" ")
    m = re.fullmatch(r"(\d{2}:\d{2}:\d{2})(?:\.(\d+))?\s*([+-]\d{2})(?::?(\d{2}))?", rest)
    assert m, text
    clock, fraction, hours, minutes = m.groups()
    offset = f"{hours}:{minutes or '00'}"
    return datetime.fromisoformat(f"{date_part} {clock}.{(fraction or '0')[:6].ljust(6, '0')}{offset}")


def _as_json(stored):
    return json.loads(stored) if isinstance(stored, str) else stored


def test_a_numeric_keeps_every_digit_its_type_declares(target):
    schema = SourceSchema(stream="t", columns={"id": "integer", "n": "numeric(38,9)"})
    value = Decimal("12345678901234567890.123456789")
    _load(target, [_rec({"id": 1, "n": value})], schema)
    [(stored,)] = target.rows("t", ["n"])
    assert Decimal(str(stored)) == value


def test_a_value_that_doesnt_fit_its_column_fails_without_naming_the_value(target):
    # The error's headline goes out in alerts: never a value from a row (#257, #172, #337).
    schema = SourceSchema(stream="t", columns={"id": "integer", "n": "integer"})
    value = "-".join(["SECRET", "4711"])  # built, so the traceback's own source lines can't hold it
    with pytest.raises(PipelineConfigError) as failed:
        _load(target, [_rec({"id": 1, "n": value})], schema)
    assert value not in str(failed.value)
    assert str(failed.value).startswith("A value of column n doesn't fit the destination column's type")
    # The run stores its whole traceback (executor: traceback.format_exc()), shown on the run's page
    # and readable through the API: the driver's error, which quotes the value, isn't chained into it.
    assert value not in "".join(traceback.format_exception(failed.value))


def test_a_value_that_reads_like_another_column_still_names_its_own(target):
    # Postgres's CONTEXT ends with the value, which can hold text shaped like its header.
    schema = SourceSchema(stream="t", columns={"id": "integer", "n": "integer", "name": "text"})
    with pytest.raises(PipelineConfigError) as failed:
        _load(target, [_rec({"id": 1, "n": "1x, column name: y", "name": "a"})], schema)
    assert str(failed.value).startswith("A value of column n doesn't fit")


def test_what_lossy_columns_names_is_exactly_what_the_destination_cuts(target):
    # #264: a time with seven fractional digits is listed as cut only by a destination that cuts it,
    # and one that doesn't list it keeps every digit.
    from ferryman.connectors.sources.azure_sql import _exact_value

    schema = SourceSchema(stream="t", columns={"id": "integer", "at": "timestamp(7) without time zone"})
    cut = any(loss["column"] == "at" for loss in target.kind.lossy_columns(schema.columns, PK))
    _load(target, [_rec({"id": 1, "at": _exact_value("2024-01-02 03:04:05.9999995")})], schema)
    [stored] = target.text("t", "at")
    # Cut, never rounded: six digits keep .999999 and stay in the same second.
    assert stored.endswith(".999999" if cut else ".9999995"), (cut, stored)


# Staging -------------------------------------------------------------------------------------------


def test_nothing_reaches_the_final_table_before_the_merge(target):
    _load(target, [_rec({"id": 1, "name": "a"})])
    dest = target.connect()
    try:
        dest.prepare_staging_table(STAGING, "t", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "changed"}), _rec({"id": 2, "name": "new"})]))
        assert target.rows("t", ["id", "name"]) == [(1, "a")]
    finally:
        dest.close()


def test_a_staging_table_no_run_holds_is_cleaned_up(target):
    target.abandon()
    if _outcome("stale_staging", target) == "none":
        assert STAGING not in target.staging_tables()
        return
    assert STAGING in target.staging_tables()
    cleaner = target.connect()
    try:
        cleaner.cleanup_stale_staging_tables([])
    finally:
        cleaner.close()
    assert STAGING not in target.staging_tables()


def test_cancel_from_another_thread_stops_a_write_and_keeps_the_table(target):
    # What the heartbeat does to a run past its time limit or whose claim is gone (on_lost): the
    # write fails, and the final table is as it was.
    import threading

    _load(target, [_rec({"id": 1, "name": "a"})])
    dest = target.connect()
    try:
        changes = dest.prepare_staging_table(STAGING, "t", SCHEMA, PK)
        if _outcome("cancel", target) == "staging":
            dest.cancel()
            with pytest.raises(RuntimeError, match="canceled"):
                dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "b"})]))
        else:
            dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "b"}), _rec({"id": 2, "name": "c"})]))
            failed: list = []

            def merge():
                try:
                    dest.merge_to_final(STAGING, "t", PK, WriteMode.MERGE, DeleteStrategy.IGNORE, refill=changes.refill)
                except Exception as exc:
                    failed.append(exc)

            release, blocked = target.stall("t")
            thread = threading.Thread(target=merge)
            try:
                thread.start()
                # Canceled only once the merge waits on the lock: a cancel before any statement
                # is active stops nothing, and the merge would finish once released.
                assert blocked(10), "the merge never reached the stall"
                dest.cancel()
            finally:
                release()
            thread.join(15)
            assert not thread.is_alive(), "the merge went on after cancel"
            assert failed
    finally:
        dest.close()
    assert target.rows("t", ["id", "name"]) == [(1, "a")]


def test_every_destination_is_in_this_suite():
    from ferryman.connectors.registry import get_registry

    # A new destination gets an adapter above, and its row in OUTCOMES where it differs.
    covered = {"postgres": "postgres", "azuresql": "azuresql", "azureblob": "delta", "snowflake": "snowflake"}
    assert set(get_registry().list_destinations()) == set(covered)
