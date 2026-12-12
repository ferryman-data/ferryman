import uuid

import pytest

from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker.executor import RunExecutor
from tests.connectors.test_azure_sql_destination import _connect as _connect_mssql
from tests.connectors.test_batch_path import (
    _CARRIED_AS_A_VALUE,
    _CARRIED_AS_TEXT,
    _TYPES,
    RecordsOnly,
    _make_types,
)
from tests.connectors.test_batch_path import _connect as _connect_pg
from tests.made import accept_found_loss, claimed_run

# A read goes from PostgreSQL to SQL Server two ways: as records, each value a Python object the
# destination checks and types, and as batches of the server's own text, which Arrow reads into
# the staging columns' types. The record path is the measure, as in test_batch_path.py: each
# column's values are loaded both ways, and the two tables must hold the same bytes, or the two
# runs must be refused in the same words.

# The columns of _TYPES whose text the destination reads itself (_from_text). The rest it reads
# only as records, or as text a record carries as the server's own.
_READ = {
    "small",
    "whole",
    "big",
    "exact",
    "single",
    "double",
    "truth",
    "body",
    "more_text",
    "wide_text",
    "short",
    "padded",
    "day",
    "moment",
    "instant",
    "clock",
    "id_",
    "bytes_",
    "whole_seconds",
    "millis",
    "centis",
}
# Values SQL Server's types refuse or that only it tells apart, beside those of _TYPES.
_MORE = {
    "money_like": ("numeric(12,2)", ["1234567890.12", "-0.01", "0.00", "9999999999.99"]),
    "scaled_down": ("numeric(6,0)", ["123456", "-1"]),
    "early": ("timestamp", ["'0001-01-01 00:00:00'", "'1500-06-15 12:00:00.5'", "'9999-12-31 23:59:59.999999'"]),
    "tenths": ("timestamp(1) with time zone", ["'2024-02-01 10:00:00.16+00'", "'1969-12-31 23:59:59.9-08'"]),
    "seconds_only": ("timestamp(0) with time zone", ["'2024-02-01 10:00:00.6+05:30'"]),
    "half_hour": ("timestamptz", ["'2024-02-29 12:00:00+05:30'", "'2024-02-29 12:00:00.1+05:30'"]),
    "one_emoji_too_many": ("character varying(4)", ["'😀😀😀'"]),
    "emoji_that_fit": ("character varying(4)", ["'😀😀'", "'aé中'"]),
    "tiny_floats": ("real", ["1e-45", "-3.4028235e38", "0.1"]),
}
_READ_MORE = set(_MORE)
# A type it could fill only by rounding a value itself, which stays a record's: a numeric of any
# scale (rounded to the column's 18 digits).
_ON_RECORDS = {"any_number"}


class Counted(AzureSqlDestination):
    ways: list[str] = []

    def write_staging(self, staging_table, records):
        Counted.ways.append("records")
        return super().write_staging(staging_table, records)

    def write_batch(self, staging_table, batch):
        Counted.ways.append("batches")
        return super().write_batch(staging_table, batch)


@pytest.fixture
def places(pg_config, mssql_config):
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        _make_types(cur)
    conn.close()
    made = {}
    conn = _connect_mssql(mssql_config)
    for way in ("by_records", "by_batches"):
        made[way] = f"{way}_{uuid.uuid4().hex[:10]}"
        conn.cursor().execute(f"CREATE SCHEMA {made[way]}")
    conn.close()
    return pg_config, mssql_config, made


def _make_table(pg_config, table: str, columns: dict, values: dict | None = None, key: str = "id integer") -> int:
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        defs = ", ".join(f"{name} {kind}" for name, (kind, _) in columns.items())
        cur.execute(f"CREATE TABLE src.{table} ({key} PRIMARY KEY, {defs})")
        row = 0
        for name, (_, listed) in columns.items():
            for value in (values or {}).get(name, listed):
                row += 1
                cur.execute(f"INSERT INTO src.{table} (id, {name}) VALUES ({row}, {value})")
        cur.execute(f"INSERT INTO src.{table} (id) VALUES ({row + 1})")
    conn.close()
    return row + 1


def _pipeline(session, tenant, places, way: str, stream: str, **more):
    pg_config, mssql_config, made = places
    source = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"source {uuid.uuid4().hex[:6]}",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    destination = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"destination {uuid.uuid4().hex[:6]}",
        connector="azuresql",
        config={**mssql_config, "schema": made[way]},
    )
    session.add_all([source, destination])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"{stream} {way} {uuid.uuid4().hex[:6]}",
        source_config_id=source.id,
        destination_config_id=destination.id,
        stream=stream,
        primary_key_columns=["id"],
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
        **{"read_strategy": ReadStrategy.FULL_LOAD, "write_mode": WriteMode.MERGE, **more},
    )
    session.add(pipeline)
    session.flush()
    return pipeline


def _run(session, pipeline, source=PostgresSource):
    registry = ConnectorRegistry()
    registry.register_source(source)
    registry.register_destination(Counted)
    Counted.ways = []
    run = claimed_run(session, pipeline)
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=7).execute(run.id)
    session.refresh(run)
    if run.status is RunStatus.CONFIG_ERROR and accept_found_loss(session, pipeline):
        return _run(session, pipeline, source)
    return run, set(Counted.ways)


def _both_ways(session, tenant, places, stream: str, **settings):
    by_records, ways = _run(session, _pipeline(session, tenant, places, "by_records", stream, **settings), RecordsOnly)
    assert ways <= {"records"}
    by_batches, ways = _run(session, _pipeline(session, tenant, places, "by_batches", stream, **settings))
    return by_records, by_batches, ways


def _sql(mssql_config, statement: str, *params) -> list:
    conn = _connect_mssql(mssql_config)
    cur = conn.cursor()
    cur.execute(statement, *params)
    rows = [tuple(r) for r in cur.fetchall()]
    conn.close()
    return rows


def _columns(mssql_config, schema: str, table: str) -> list:
    return _sql(
        mssql_config,
        "SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.collation_name, "
        "c.is_nullable FROM sys.columns c WHERE c.object_id = OBJECT_ID(?) ORDER BY c.name",
        f"{schema}.{table}",
    )


def _differing(places, table: str, columns) -> list:
    # The key and column of every value the two final tables don't hold as the same bytes, a NULL
    # against a value included: a text's every character, a float's every bit, a time's offset.
    _, mssql_config, made = places
    r, b = (f"{made[way]}.[{table}]" for way in ("by_records", "by_batches"))
    found = []
    for column in columns:
        c = f"[{column}]"
        found += [
            (key, column)
            for (key,) in _sql(
                mssql_config,
                f"SELECT COALESCE(r.id, b.id) FROM {r} r FULL JOIN {b} b ON r.id = b.id "
                f"WHERE r.id IS NULL OR b.id IS NULL OR (r.{c} IS NULL AND b.{c} IS NOT NULL) "
                f"OR (r.{c} IS NOT NULL AND b.{c} IS NULL) "
                f"OR CONVERT(varbinary(max), r.{c}) <> CONVERT(varbinary(max), b.{c})",
            )
        ]
    return found


def _reason(run) -> str:
    # A refusal's own words: the traceback above them names the path that raised.
    return (run.error_message or "").strip().splitlines()[-1] if run.error_message else ""


def _lands_the_same(session, tenant, places, table: str, columns: dict, values: dict | None = None):
    # Both ways succeed and hold the same, or both are refused in the same words. Which of the
    # two, and how the batches' run staged its rows.
    _, mssql_config, made = places
    rows = _make_table(places[0], table, columns, values)
    by_records, by_batches, ways = _both_ways(session, tenant, places, table)

    assert by_batches.status == by_records.status, (by_records.error_message, by_batches.error_message)
    assert _reason(by_batches) == _reason(by_records)
    if by_records.status != RunStatus.SUCCEEDED:
        assert by_records.status == RunStatus.CONFIG_ERROR, by_records.error_message
        return False, ways
    assert by_records.records_written == by_batches.records_written == rows
    assert _columns(mssql_config, made["by_records"], table) == _columns(mssql_config, made["by_batches"], table)
    assert _differing(places, table, ["id", *columns]) == []
    return True, ways


_EVERY = {**_TYPES, **_MORE, **_CARRIED_AS_TEXT, **_CARRIED_AS_A_VALUE}


@pytest.mark.parametrize("name", sorted(_EVERY))
def test_each_type_lands_or_is_refused_as_the_record_path_does_it(pg_config, session, tenant, places, name):
    kind, values = _EVERY[name]
    landed, ways = _lands_the_same(session, tenant, places, "every", {name: (kind, values)})
    # A column with a value SQL Server refuses fails its whole run: each value then alone, so one
    # refusal doesn't stand in for the values beside it.
    outcomes = [landed]
    if not landed:
        for n, value in enumerate(values):
            one, _ = _lands_the_same(session, tenant, places, f"one_{n}", {name: (kind, [value])})
            outcomes.append(one)

    if name in _READ | _READ_MORE | set(_CARRIED_AS_TEXT):
        assert ways == {"batches"}
        # Never only refusals: at least one value of each such type was read from text and landed.
        assert any(outcomes) or name == "one_emoji_too_many"
    elif name in _CARRIED_AS_A_VALUE or name in _ON_RECORDS:
        assert ways == {"records"}


def test_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(pg_config, session, tenant, places):
    # What every rule of the batch path comes to: rows an earlier version loaded by records are
    # the same rows to a run by batches, so it writes nothing.
    good = {
        "small": ("smallint", ["-32768", "32767"]),
        "big": ("bigint", ["-9223372036854775808", "9223372036854775807"]),
        "exact": ("numeric(38,10)", ["12345678901234567890.1234567890", "-0.0000000001", "0"]),
        "single": ("real", ["1.1", "-0.0", "3.4028235e38"]),
        "double": ("double precision", ["0.1", "1e-320", "-0.0"]),
        "truth": ("boolean", ["true", "false"]),
        "body": ("text", ["''", "' '", "'NULL'", "E'a\\tb'", "E'a\\r\\nb'", "E'back\\\\slash'", "'Zoë 中文 😀'"]),
        "short": ("character varying(20)", ["''", "'twenty characters ok'"]),
        "padded": ("character(5)", ["'ab'", "''"]),
        "day": ("date", ["'9999-12-31'", "'0001-01-01'"]),
        "moment": ("timestamp", ["'2024-02-29 12:00:00.123456'", "'2024-02-29 12:00:00.1'", "'1500-01-01 00:00:00'"]),
        "instant": ("timestamptz", ["'2024-02-29 12:00:00.123456+02'", "'2024-02-29 12:00:00.5+05:30'"]),
        "millis": ("timestamp(3) with time zone", ["'2024-02-01 10:00:00.1236+00'"]),
        "clock": ("time", ["'00:00:00'", "'12:34:56.123456'", "'12:34:56.1'"]),
        "id_": ("uuid", ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"]),
        "span": ("interval", ["'1 year 2 mons 3 days 04:05:06.789'"]),
        "bytes_": ("bytea", ["'\\x'", "'\\x00ff5c'", "decode(repeat('00', 5000), 'hex')"]),
    }
    rows = _make_table(places[0], "things", good)
    pipeline = _pipeline(session, tenant, places, "by_batches", "things")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (rows, 0)


def test_bytes_land_by_batches_where_the_source_writes_them_escaped(pg_config, session, tenant, places):
    # SQL Server reads bytes only from hex. A database set to bytea_output = escape still hands a
    # bytea column over as hex, so its table goes by batches and lands the bytes a record carries.
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        database = cur.fetchone()[0]
        cur.execute(f"ALTER DATABASE \"{database}\" SET bytea_output = 'escape'")
    conn.close()
    try:
        landed, ways = _lands_the_same(
            session, tenant, places, "things", {"raw": ("bytea", ["'\\x00ff5c'", "'plain'", "'\\x'"])}
        )
    finally:
        conn = _connect_pg(pg_config)
        with conn.cursor() as cur:
            cur.execute(f'ALTER DATABASE "{database}" RESET bytea_output')
        conn.close()

    assert landed and ways == {"batches"}
    assert _sql(places[1], f"SELECT raw FROM {places[2]['by_batches']}.things ORDER BY id") == [
        (b"\x00\xff\x5c",),
        (b"plain",),
        (b"",),
        (None,),
    ]


def test_bytes_longer_than_their_column_are_refused_as_a_records_are(pg_config, session, tenant, places):
    # A key column of bytes is varbinary of a length: a longer value is refused by both ways alike.
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE src.things (id bytea PRIMARY KEY, n integer)")
        cur.execute("INSERT INTO src.things VALUES (decode(repeat('ab', 2000), 'hex'), 1)")
    conn.close()

    by_records, by_batches, ways = _both_ways(session, tenant, places, "things")

    assert by_records.status == by_batches.status == RunStatus.CONFIG_ERROR
    assert _reason(by_records) == _reason(by_batches)
    assert ways == {"batches"}


def test_an_incremental_read_goes_by_batches_and_takes_only_what_changed(pg_config, session, tenant, places):
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, n integer, at timestamp NOT NULL)")
        cur.execute(
            "INSERT INTO src.things SELECT i, i, '2024-01-01'::timestamp + i * interval '1 second' FROM generate_series(1, 50) i"
        )
    conn.close()
    pipeline = _pipeline(
        session,
        tenant,
        places,
        "by_batches",
        "things",
        read_strategy=ReadStrategy.INCREMENTAL,
        read_config={"cursor_column": "at"},
    )
    first, ways = _run(session, pipeline)
    assert ways == {"batches"} and first.status == RunStatus.SUCCEEDED, first.error_message
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("UPDATE src.things SET n = -n, at = '2025-01-01' WHERE id <= 5")
    conn.close()
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert first.records_written == 50
    # The row at the watermark is read again, and changes nothing.
    assert (again.records_extracted, again.records_written) == (6, 5)


def test_a_batch_larger_than_a_copy_is_staged_in_several_copies_with_every_row_once(
    pg_config, session, tenant, places, monkeypatch
):
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 20_000)
    monkeypatch.setattr(azure_sql, "_LEAST_STAGE_CHARS", 20_000)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 20_000)
    copies = []
    real = azure_sql.AzureSqlDestination._copy

    def counted(self, staging_table, stage, batch, full, copied):
        copies.append((batch.num_rows, full, copied))
        return real(self, staging_table, stage, batch, full, copied)

    monkeypatch.setattr(azure_sql.AzureSqlDestination, "_copy", counted)
    _, mssql_config, made = places
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, body text)")
        cur.execute("INSERT INTO src.things SELECT i, repeat('x', 90) FROM generate_series(1, 1000) i")
    conn.close()
    run, ways = _run(session, _pipeline(session, tenant, places, "by_batches", "things"))

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert ways == {"batches"}
    assert len(copies) > 2
    assert sum(rows for rows, _, _ in copies) == 1000
    # Each copy is told how many rows were staged before it, and none is a tail of a few rows.
    assert [copied for _, _, copied in copies] == [sum(rows for rows, _, _ in copies[:n]) for n in range(len(copies))]
    assert min(rows for rows, _, _ in copies) * 4 >= max(rows for rows, _, _ in copies)
    assert _sql(mssql_config, f"SELECT COUNT(*), COUNT(DISTINCT id) FROM {made['by_batches']}.things") == [(1000, 1000)]


def test_each_copy_of_a_batch_is_the_size_the_copy_before_left(pg_config, session, tenant, places, monkeypatch):
    # A quick copy doubles the size: the copies after it in the same batch are of the new size,
    # and only one that reached it counts as full, so the size never runs ahead of the copies.
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 10_000)
    monkeypatch.setattr(azure_sql, "_LEAST_STAGE_CHARS", 10_000)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 80_000)
    # Every copy counts as quick, however busy the machine: the sizes below follow from that.
    monkeypatch.setattr(azure_sql, "_QUICK_COPY_SECONDS", 3600)
    monkeypatch.setattr(azure_sql, "_SLOW_COPY_SECONDS", 3600)
    copies = []
    real = azure_sql.AzureSqlDestination._copy

    def counted(self, staging_table, stage, batch, full, copied):
        copies.append((batch.num_rows, stage.chars))
        return real(self, staging_table, stage, batch, full, copied)

    monkeypatch.setattr(azure_sql.AzureSqlDestination, "_copy", counted)
    _, mssql_config, made = places
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, body text)")
        cur.execute("INSERT INTO src.things SELECT i, repeat('x', 90) FROM generate_series(1, 5000) i")
    conn.close()
    run, ways = _run(session, _pipeline(session, tenant, places, "by_batches", "things"))

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert ways == {"batches"}
    sizes = [chars for _, chars in copies]
    assert sizes[:4] == [10_000, 20_000, 40_000, 80_000]
    first = copies[0][0]
    assert [round(rows / first) for rows, _ in copies[:4]] == [1, 2, 4, 8]
    assert sum(rows for rows, _ in copies) == 5000
    assert _sql(mssql_config, f"SELECT COUNT(*), COUNT(DISTINCT id) FROM {made['by_batches']}.things") == [(5000, 5000)]


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/St_Johns", "UTC"])
def test_an_instant_lands_with_the_offset_the_source_database_writes_it_in(pg_config, session, tenant, places, zone):
    # The server writes a timestamptz at its session's offset, +05:30 or -03:30 as soon as +00,
    # and a record's datetime carries that offset into the column.
    conn = _connect_pg(pg_config)
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        database = cur.fetchone()[0]
        cur.execute(f"ALTER DATABASE \"{database}\" SET timezone = '{zone}'")
    conn.close()
    try:
        columns = {
            "instant": (
                "timestamptz",
                ["'2024-02-29 12:00:00.123456+00'", "'2024-07-01 00:00:00+00'", "'1969-12-31 23:59:59.5+00'"],
            ),
            "tenths": ("timestamp(1) with time zone", ["'2024-02-01 10:00:00.16+00'"]),
        }
        landed, ways = _lands_the_same(session, tenant, places, "things", columns)
    finally:
        conn = _connect_pg(pg_config)
        with conn.cursor() as cur:
            cur.execute(f'ALTER DATABASE "{database}" RESET timezone')
        conn.close()

    assert landed
    assert ways == {"batches"}
