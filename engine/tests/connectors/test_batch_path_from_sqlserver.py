import uuid
from datetime import datetime, timezone

import psycopg2
import pytest
import sqlalchemy as sa

from ferryman.connectors.base import ChangeRead, ExactDatetime
from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources.azure_sql import AzureSqlSource, _as_text, _highest
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.worker.executor import RunExecutor
from tests.connectors.test_azure_sql_destination import _connect as _connect_mssql
from tests.made import accept_found_loss, claimed_run

# A read goes from SQL Server two ways: as records, each value a Python object pyodbc made, and
# as batches of the server's own text for each value (AzureSqlSource._as_text), which the
# destination reads. The record path is the measure, as in test_batch_path.py: each type's values
# are loaded both ways, into PostgreSQL and into SQL Server, and the two tables must hold the same,
# or the two runs must be refused in the same words.

_TYPES = {
    "tiny": ("tinyint", ["0", "255"]),
    "small": ("smallint", ["-32768", "32767"]),
    "whole": ("int", ["-2147483648", "2147483647", "0"]),
    "big": ("bigint", ["-9223372036854775808", "9223372036854775807"]),
    "truth": ("bit", ["1", "0"]),
    "exact": ("decimal(38,10)", ["1234567890123456789012345678.1234567890", "-0.0000000001", "0"]),
    "fraction": ("numeric(5,5)", ["0.5", "-0.99999", "0"]),
    "counted": ("decimal(18,0)", ["123456789012345678", "-1"]),
    "price": ("money", ["922337203685477.5807", "-922337203685477.5808", "0.0001", "0"]),
    "small_price": ("smallmoney", ["214748.3647", "-214748.3648", "1.5"]),
    "double": (
        "float",
        [
            "0.1",
            "1e300",
            "-2.2250738585072014e-308",
            "4.9e-324",
            "1.7976931348623157e308",
            "0",
            "123456789.125",
            "1e22",
        ],
    ),
    "single": ("real", ["0.1", "3.4028235e38", "1.17549435e-38", "16777217", "-1.1", "0"]),
    "short_float": ("float(24)", ["1e-10", "123456789"]),
    "body": (
        "nvarchar(max)",
        [
            "N''",
            "N' '",
            "N'NULL'",
            "N'a' + NCHAR(9) + N'b'",
            "N'a' + NCHAR(13) + NCHAR(10) + N'b'",
            "N'back\\slash \\N \\x41'",
            "N'\"quoted\", ''single'''",
            "N'Zoë 中文 😀'",
            "N'a' + NCHAR(0) + N'b'",
            "REPLICATE(CONVERT(nvarchar(max), N'wide '), 3000)",
        ],
    ),
    "short": ("nvarchar(20)", ["N''", "N'twenty characters ok'", "N'trailing  '"]),
    "padded": ("nchar(5)", ["N'ab'", "N''", "N'é'"]),
    "code_page": ("varchar(40)", ["'plain'", "'café'", "''", "'a' + CHAR(0) + 'b'"]),
    "code_page_padded": ("char(4)", ["'ab'", "''"]),
    "long_code_page": ("varchar(max)", ["'x'", "REPLICATE(CONVERT(varchar(max), 'y'), 9000)"]),
    "old_text": ("text", ["'old text'", "''"]),
    "old_ntext": ("ntext", ["N'old ntext é'", "N''"]),
    "day": ("date", ["'0001-01-01'", "'9999-12-31'", "'2024-02-29'"]),
    "moment": ("datetime", ["'1753-01-01'", "'9999-12-31 23:59:59.997'", "'2024-02-29 12:00:00.003'"]),
    "minute": ("smalldatetime", ["'1900-01-01'", "'2079-06-06 23:59'", "'2024-02-29 12:34'"]),
    "seven": (
        "datetime2(7)",
        [
            "'0001-01-01'",
            "'9999-12-31 23:59:59.9999999'",
            "'2024-02-29 12:00:00.1234567'",
            "'2024-02-29 12:00:00.9999995'",
        ],
    ),
    "six": ("datetime2(6)", ["'2024-02-29 12:00:00.123456'", "'2024-02-29 12:00:00.999999'", "'1500-06-15'"]),
    "three": ("datetime2(3)", ["'2024-02-29 12:00:00.123'", "'2024-02-29 12:00:00'"]),
    "seconds": ("datetime2(0)", ["'2024-02-29 12:00:00'", "'0001-01-01'"]),
    "instant": (
        "datetimeoffset(7)",
        [
            "'2024-02-29 12:00:00.1234567 +05:30'",
            "'0001-01-01 00:00:00 +00:00'",
            "'9999-12-31 23:59:59.9999999 +08:00'",
            "'2024-02-29 12:00:00.9999995 +14:00'",
            "'2024-02-29 12:00:00 -03:30'",
        ],
    ),
    "instant_two": ("datetimeoffset(2)", ["'2024-02-29 12:00:00.12 -08:00'", "'2024-02-29 12:00:00 +00:00'"]),
    "instant_none": ("datetimeoffset(0)", ["'2024-02-29 12:00:00 +05:45'"]),
    "clock": ("time(7)", ["'23:59:59.9999999'", "'00:00:00'", "'12:34:56.1234567'", "'12:34:56.9999995'"]),
    "clock_three": ("time(3)", ["'01:02:03.5'", "'00:00:00'"]),
    "clock_none": ("time(0)", ["'01:02:03'"]),
    "id_": ("uniqueidentifier", ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'", "'00000000-0000-0000-0000-000000000000'"]),
    "bytes_": ("varbinary(10)", ["0x00FF", "0x", "0xDEADBEEF"]),
    "many_bytes": (
        "varbinary(max)",
        ["0x01", "0x", "CONVERT(varbinary(max), REPLICATE(CONVERT(varchar(max), 'z'), 9000))"],
    ),
    "fixed_bytes": ("binary(4)", ["0x01", "0x00000000"]),
    "picture": ("image", ["0xDEAD", "0x"]),
    "document": ("xml", ["'<a b=\"1\">x &amp; y</a>'", "''", "N'<t>é 中</t>'"]),
    "anything": (
        "sql_variant",
        ["CAST(1.50 AS decimal(5,2))", "N'text'", "CAST(0.1 AS float)", "CAST('2024-02-29' AS date)"],
    ),
    "place": ("hierarchyid", ["'/1/2/'", "'/'"]),
    "shape": ("geometry", ["geometry::STGeomFromText('POINT (1 2)', 0)"]),
}


class RecordsOnly(AzureSqlSource):
    batch_text = None


class CountedPostgres(PostgresDestination):
    def write_staging(self, staging_table, records):
        _WAYS.append("records")
        return super().write_staging(staging_table, records)

    def write_batch(self, staging_table, batch):
        _WAYS.append("batches")
        return super().write_batch(staging_table, batch)


class CountedSqlServer(AzureSqlDestination):
    def write_staging(self, staging_table, records):
        _WAYS.append("records")
        return super().write_staging(staging_table, records)

    def write_batch(self, staging_table, batch):
        _WAYS.append("batches")
        return super().write_batch(staging_table, batch)


_WAYS: list[str] = []


def _ms(mssql_config, statement: str, *params) -> list:
    conn = _connect_mssql(mssql_config)
    cur = conn.cursor()
    cur.execute(statement, *params)
    rows = [tuple(r) for r in cur.fetchall()] if cur.description else []
    conn.close()
    return rows


def _pg(pg_config, statement: str, params=None) -> list:
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(statement, params)
        rows = cur.fetchall() if cur.description else []
    conn.close()
    return rows


@pytest.fixture
def places(pg_config, mssql_config):
    tag = uuid.uuid4().hex[:10]
    made = {"src": f"src_{tag}", "by_records": f"by_records_{tag}", "by_batches": f"by_batches_{tag}"}
    for schema in made.values():
        _ms(mssql_config, f"CREATE SCHEMA {schema}")
    for way in ("by_records", "by_batches"):
        _pg(pg_config, f"CREATE SCHEMA {made[way]}")
    return pg_config, mssql_config, made


def _make_table(places, table: str, columns: dict, key: str = "id int") -> int:
    _, mssql_config, made = places
    defs = ", ".join(f"[{name}] {kind}" for name, (kind, _) in columns.items())
    _ms(mssql_config, f"CREATE TABLE {made['src']}.[{table}] ({key} PRIMARY KEY, {defs})")
    row = 0
    for name, (_, listed) in columns.items():
        for value in listed:
            row += 1
            _ms(mssql_config, f"INSERT INTO {made['src']}.[{table}] (id, [{name}]) SELECT {row}, {value}")
    _ms(mssql_config, f"INSERT INTO {made['src']}.[{table}] (id) VALUES ({row + 1})")
    return row + 1


def _pipeline(session, tenant, places, into: str, way: str, stream: str, page_size: int = 3, **more):
    pg_config, mssql_config, made = places
    source = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"source {uuid.uuid4().hex[:6]}",
        connector="azuresql",
        config={**mssql_config, "schema": made["src"], "page_size": page_size},
    )
    destination = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"destination {uuid.uuid4().hex[:6]}",
        connector=into,
        config={**(pg_config if into == "postgres" else mssql_config), "schema": made[way]},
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
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
        **{
            "read_strategy": ReadStrategy.FULL_LOAD,
            "write_mode": WriteMode.MERGE,
            "delete_strategy": DeleteStrategy.IGNORE,
            **more,
        },
    )
    session.add(pipeline)
    session.flush()
    return pipeline


def _run(session, pipeline, source=AzureSqlSource):
    registry = ConnectorRegistry()
    registry.register_source(source)
    registry.register_destination(CountedPostgres)
    registry.register_destination(CountedSqlServer)
    _WAYS.clear()
    run = claimed_run(session, pipeline)
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=7).execute(run.id)
    session.refresh(run)
    if run.status is RunStatus.CONFIG_ERROR and accept_found_loss(session, pipeline):
        return _run(session, pipeline, source)
    return run, set(_WAYS)


def _reason(run) -> str:
    return (run.error_message or "").strip().splitlines()[-1] if run.error_message else ""


def _differing(places, into: str, table: str, columns) -> list:
    # The key and column of every value the two final tables don't hold alike, a NULL against a
    # value included: in SQL Server by their bytes, in PostgreSQL by the text it writes of each.
    pg_config, mssql_config, made = places
    found = []
    for column in columns:
        if into == "postgres":
            r, b = (f'{made[way]}."{table}"' for way in ("by_records", "by_batches"))
            rows = _pg(
                pg_config,
                f"SELECT COALESCE(r.id, b.id) FROM {r} r FULL JOIN {b} b ON r.id = b.id "
                f'WHERE r.id IS NULL OR b.id IS NULL OR r."{column}"::text IS DISTINCT FROM b."{column}"::text',
            )
        else:
            r, b = (f"{made[way]}.[{table}]" for way in ("by_records", "by_batches"))
            c = f"[{column}]"
            rows = _ms(
                mssql_config,
                f"SELECT COALESCE(r.id, b.id) FROM {r} r FULL JOIN {b} b ON r.id = b.id "
                f"WHERE r.id IS NULL OR b.id IS NULL OR (r.{c} IS NULL AND b.{c} IS NOT NULL) "
                f"OR (r.{c} IS NOT NULL AND b.{c} IS NULL) "
                f"OR CONVERT(varbinary(max), r.{c}) <> CONVERT(varbinary(max), b.{c})",
            )
        found += [(key, column) for (key,) in rows]
    return found


def _column_types(places, into: str, schema: str, table: str) -> list:
    pg_config, mssql_config, _ = places
    if into == "postgres":
        return _pg(
            pg_config,
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull FROM pg_attribute a "
            "WHERE a.attrelid = %s::regclass AND a.attnum > 0 ORDER BY a.attname",
            (f'{schema}."{table}"',),
        )
    return _ms(
        mssql_config,
        "SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.collation_name, "
        "c.is_nullable FROM sys.columns c WHERE c.object_id = OBJECT_ID(?) ORDER BY c.name",
        f"{schema}.{table}",
    )


def _lands_the_same(session, tenant, places, into: str, table: str, columns: dict, **settings):
    # Both ways succeed and hold the same, or both are refused in the same words. Which of the
    # two, and how the batches' run staged its rows.
    made = places[2]
    rows = _make_table(places, table, columns)
    by_records, ways = _run(
        session, _pipeline(session, tenant, places, into, "by_records", table, **settings), RecordsOnly
    )
    assert ways <= {"records"}
    by_batches, ways = _run(session, _pipeline(session, tenant, places, into, "by_batches", table, **settings))

    assert by_batches.status == by_records.status, (by_records.error_message, by_batches.error_message)
    assert _reason(by_batches) == _reason(by_records)
    if by_records.status != RunStatus.SUCCEEDED:
        assert by_records.status == RunStatus.CONFIG_ERROR, by_records.error_message
        return False, ways
    assert by_records.records_written == by_batches.records_written == rows
    assert _column_types(places, into, made["by_records"], table) == _column_types(
        places, into, made["by_batches"], table
    )
    assert _differing(places, into, table, ["id", *columns]) == []
    return True, ways


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
@pytest.mark.parametrize("name", sorted(_TYPES))
def test_each_type_lands_as_the_record_path_lands_it(session, tenant, places, into, name):
    kind, values = _TYPES[name]
    landed, ways = _lands_the_same(session, tenant, places, into, "every", {name: (kind, values)})
    outcomes = [landed]
    if not landed:
        # A value the destination refuses fails its whole run: each value then alone, so one
        # refusal doesn't stand in for the values beside it.
        for n, value in enumerate(values):
            one, _ = _lands_the_same(session, tenant, places, into, f"one_{n}", {name: (kind, [value])})
            outcomes.append(one)

    assert ways == {"batches"}
    assert any(outcomes)


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(session, tenant, places, into):
    # What every rule of the batch path comes to: rows an earlier version loaded by records are
    # the same rows to a run by batches, so it writes nothing.
    rows = _make_table(places, "things", _TYPES)
    pipeline = _pipeline(session, tenant, places, into, "by_batches", "things")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (rows, 0)


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_key_of_each_kind_matches_the_rows_loaded_by_records(session, tenant, places, into):
    # A key is where a value landed another way costs most: a second row for the key.
    _, mssql_config, made = places
    keys = {
        "by_id": ("uniqueidentifier", "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"),
        "by_time": ("datetime2(7)", "'2024-02-29 12:00:00.9999995'"),
        "by_instant": ("datetimeoffset(7)", "'2024-02-29 12:00:00.9999995 +05:30'"),
        "by_name": ("nvarchar(50)", "N'Zoë 中文 😀'"),
        "by_number": ("decimal(20,5)", "-123456789012345.12345"),
        "by_day": ("date", "'0001-01-01'"),
    }
    for table, (kind, value) in keys.items():
        _ms(mssql_config, f"CREATE TABLE {made['src']}.{table} (id {kind} NOT NULL PRIMARY KEY, n int)")
        _ms(mssql_config, f"INSERT INTO {made['src']}.{table} (id, n) SELECT {value}, 1")
        pipeline = _pipeline(session, tenant, places, into, "by_batches", table)
        first, ways = _run(session, pipeline, RecordsOnly)
        assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
        again, ways = _run(session, pipeline)

        assert again.status == RunStatus.SUCCEEDED, (table, again.error_message)
        assert ways == {"batches"}, table
        assert (first.records_written, again.records_written) == (1, 0), table


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
@pytest.mark.parametrize(
    "kind, values, indexed",
    [
        ("datetime2(7)", ["'2024-01-01 00:00:00.1234567'", "'2024-01-02 00:00:00.9999995'", "'2024-01-03'"], True),
        ("datetime2(7)", ["'2024-01-01 00:00:00.1234567'", "'2024-01-02 00:00:00.9999995'", "'2024-01-03'"], False),
        ("datetime", ["'2024-01-01'", "'2024-01-02 10:00:00.997'", "'2024-01-03'"], True),
        (
            "datetimeoffset(7)",
            ["'2024-01-01 00:00:00 +14:00'", "'2024-01-01 00:00:00 -08:00'", "'2024-01-01 01:00:00.5 +00:00'"],
            False,
        ),
        ("time(7)", ["'01:00:00'", "'23:59:59.9999999'", "'12:00:00'"], False),
        ("bigint", ["1", "50", "7"], True),
        ("rowversion", None, False),
        ("date", ["'2024-01-01'", "'2024-03-01'", "'2024-02-01'"], False),
    ],
)
def test_an_incremental_read_saves_the_watermark_the_record_path_saves(
    session, tenant, places, into, kind, values, indexed
):
    # Both ways read the same rows and keep the same watermark, on the first read and on the
    # next, which takes only the rows past it; in pages where an index orders them, else in one query.
    _, mssql_config, made = places
    src = f"{made['src']}.things"
    _ms(mssql_config, f"CREATE TABLE {src} (id int PRIMARY KEY, n int, at {kind} NULL)")
    if indexed:
        _ms(mssql_config, f"CREATE INDEX by_at ON {src} (at)")
    for i in range(3):
        if values is None:
            _ms(mssql_config, f"INSERT INTO {src} (id, n) VALUES ({i + 1}, {i})")
        else:
            _ms(mssql_config, f"INSERT INTO {src} (id, n, at) SELECT {i + 1}, {i}, {values[i]}")
    settings = {"read_strategy": ReadStrategy.INCREMENTAL, "read_config": {"cursor_column": "at"}}
    by_records = _pipeline(session, tenant, places, into, "by_records", "things", page_size=2, **settings)
    by_batches = _pipeline(session, tenant, places, into, "by_batches", "things", page_size=2, **settings)

    first, ways = _run(session, by_records, RecordsOnly)
    assert first.status == RunStatus.SUCCEEDED and ways == {"records"}, first.error_message
    way = {"batches"}
    second, ways = _run(session, by_batches)
    assert second.status == RunStatus.SUCCEEDED and ways == way, second.error_message
    assert first.records_written == second.records_written == 3
    assert first.checkpoint_data == second.checkpoint_data
    assert first.checkpoint_data

    if values is None:
        _ms(mssql_config, f"UPDATE {src} SET n = 10 WHERE id = 2")
    else:
        _ms(mssql_config, f"UPDATE {src} SET n = 10 WHERE at = (SELECT MAX(at) FROM {src})")
    third, ways = _run(session, by_records, RecordsOnly)
    fourth, ways = _run(session, by_batches)
    assert third.status == fourth.status == RunStatus.SUCCEEDED, (third.error_message, fourth.error_message)
    assert ways == way
    assert third.records_extracted == fourth.records_extracted
    assert third.records_written == fourth.records_written
    assert third.checkpoint_data == fourth.checkpoint_data
    assert _differing(places, into, "things", ["id", "n", "at"]) == []


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_table_no_page_can_be_read_from_goes_by_batches_in_one_query(session, tenant, places, into):
    # A float key can't be paged on, so the read is one query, fetched a part at a time.
    _, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.things (id float NOT NULL PRIMARY KEY, name nvarchar(20))")
    _ms(
        mssql_config,
        f"INSERT INTO {made['src']}.things (id, name) SELECT TOP (25) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) + 0.5, "
        "N'row' FROM sys.all_objects",
    )
    pipeline = _pipeline(session, tenant, places, into, "by_batches", "things")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert first.status == RunStatus.SUCCEEDED and ways == {"records"}, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert (first.records_written, again.records_extracted, again.records_written) == (25, 25, 0)


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_only_the_copied_columns_are_read(session, tenant, places, into):
    _, mssql_config, made = places
    _ms(
        mssql_config, f"CREATE TABLE {made['src']}.things (id int PRIMARY KEY, kept nvarchar(20), left_out sql_variant)"
    )
    _ms(mssql_config, f"INSERT INTO {made['src']}.things VALUES (1, N'a', 1), (2, N'b', NULL)")
    pipeline = _pipeline(session, tenant, places, into, "by_batches", "things", read_config={"columns": ["id", "kept"]})
    run, ways = _run(session, pipeline)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert ways == {"batches"}
    assert [name for name, *_ in _column_types(places, into, made["by_batches"], "things")] == [
        "_extracted_at",
        "id",
        "kept",
    ]


def test_a_value_the_view_cant_convert_is_refused_by_its_error_number_never_its_value(session, tenant, places):
    _, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.base (id int NOT NULL PRIMARY KEY, n nvarchar(20))")
    _ms(mssql_config, f"INSERT INTO {made['src']}.base VALUES (1, N'12'), (2, N'secret-value')")
    source = AzureSqlSource()
    source.connect({**mssql_config, "schema": made["src"]})
    try:
        _ms(
            mssql_config, f"CREATE VIEW {made['src']}.things AS SELECT id, CONVERT(int, n) AS n FROM {made['src']}.base"
        )
        with pytest.raises(Exception) as refused:
            list(source.extract_batches("things", ["id", "n"]))
    finally:
        source.close()

    assert "secret-value" not in str(refused.value)
    assert str(refused.value).startswith("Reading things failed on a value it holds (SQL Server error 245)")
    assert refused.value.__cause__ is None


def test_batches_are_whole_pages_gathered_to_a_batchs_size(places, monkeypatch):
    _, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.things (id int PRIMARY KEY, name nvarchar(20))")
    _ms(
        mssql_config,
        f"INSERT INTO {made['src']}.things SELECT TOP (25) ROW_NUMBER() OVER (ORDER BY (SELECT 1)), N'row' "
        "FROM sys.all_objects",
    )
    monkeypatch.setattr("ferryman.connectors.sources.azure_sql._BATCH_BYTES", 100)
    source = AzureSqlSource()
    source.connect({**mssql_config, "schema": made["src"], "page_size": 4})
    try:
        batches = list(source.extract_batches("things", ["id", "name"]))
    finally:
        source.close()

    ids = [int(i) for batch in batches for i in batch.rows.column("id").to_pylist()]
    assert ids == list(range(1, 26))
    assert all(batch.text == "sqlserver" for batch in batches)
    assert all(batch.count % 4 == 0 for batch in batches[:-1]) and len(batches) > 1
    assert {str(kind) for batch in batches for kind in batch.rows.schema.types} == {"string"}


def test_a_type_with_no_text_form_keeps_its_table_on_records(places):
    _, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.things (id int PRIMARY KEY, name nvarchar(20))")
    source = AzureSqlSource()
    source.connect({**mssql_config, "schema": made["src"]})
    try:
        assert source.hands_over("things", ["id", "name"])
        assert not source.hands_over("things", ["id", "gone"])
        assert source.carried_as_text("things", ["id", "name"]) == {"name"}
    finally:
        source.close()
    assert _as_text("c", "vector") is None
    assert _as_text("c", "json") is None
    assert _as_text("a]b", "datetime2(7)") == "CONVERT(varchar(40), [a]]b], 121) AS [a]]b]"


def test_the_highest_cursor_is_the_first_of_those_that_compare_alike():
    # As the executor keeps a record's: a later value replaces the highest only when it is past it.
    first = _highest(None, ["2024-01-01 00:00:00.1234561", None, "2024-01-01 00:00:00.1234569"], "datetime2(7)")
    assert isinstance(first, ExactDatetime)
    assert first.text == "2024-01-01T00:00:00.1234561"
    assert _highest(first, ["2024-01-01 00:00:00.1234565"], "datetime2(7)") is first
    assert _highest(first, [None], "datetime2(7)") is first
    assert _highest(None, [None], "time(7)") is None
    assert _highest(5, [3, None, 9, 9], "int") == 9
    later = datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert (
        _highest(
            None, ["2024-01-01 05:00:00.0000000 +05:00", "2024-01-01 01:00:00.0000000 +00:00"], "datetimeoffset(7)"
        )
        > later
    )


_NARROWER_KEYS = [
    ("datetime2(7)", "'2024-02-29 12:00:00.9999995'", {"azuresql": "datetime2(6)", "postgres": "timestamp(6)"}),
    ("datetime2(7)", "'2024-02-29 12:00:00.9999995'", {"azuresql": "datetime2(3)", "postgres": "timestamp(3)"}),
    ("time(7)", "'23:59:59.9999995'", {"azuresql": "time(6)", "postgres": "time(6)"}),
    ("time(7)", "'23:59:58.9999995'", {"azuresql": "time(3)", "postgres": "time(3)"}),
    (
        "datetimeoffset(7)",
        "'2024-02-29 12:00:00.9999995 +05:30'",
        {"azuresql": "datetimeoffset(6)", "postgres": "timestamptz(6)"},
    ),
    (
        "datetimeoffset(7)",
        "'2024-02-29 12:00:00.9999995 +05:30'",
        {"azuresql": "datetimeoffset(3)", "postgres": "timestamptz(3)"},
    ),
]


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
@pytest.mark.parametrize("kind, value, held", _NARROWER_KEYS)
def test_a_seven_digit_key_matches_the_row_records_put_under_a_narrower_key(
    session, tenant, places, into, kind, value, held
):
    # The table was there first, its key holding fewer digits than the source's: both ways must
    # make the same key of the seventh digit, or the reload inserts a second row.
    pg_config, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.things (id {kind} NOT NULL PRIMARY KEY, n int)")
    _ms(mssql_config, f"INSERT INTO {made['src']}.things (id, n) SELECT {value}, 1")
    if into == "postgres":
        _pg(pg_config, f"CREATE TABLE {made['by_batches']}.things (id {held[into]} NOT NULL PRIMARY KEY, n int)")
    else:
        _ms(mssql_config, f"CREATE TABLE {made['by_batches']}.things (id {held[into]} NOT NULL PRIMARY KEY, n int)")
    pipeline = _pipeline(session, tenant, places, into, "by_batches", "things")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (1, 0)
    count = f"SELECT COUNT(*) FROM {made['by_batches']}.things"
    rows = _pg(pg_config, count) if into == "postgres" else _ms(mssql_config, count)
    assert rows[0][0] == 1


def test_a_float_goes_by_batches_only_where_the_server_writes_its_every_digit(places, monkeypatch):
    _, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.things (id int PRIMARY KEY, f float, r real, name nvarchar(20))")
    source = AzureSqlSource()
    source.connect({**mssql_config, "schema": made["src"]})
    try:
        assert source.hands_over("things", ["id", "f", "r"])
        # A server before 2016 takes style 3 for the default, six digits.
        monkeypatch.setattr(
            "ferryman.connectors.sources.azure_sql._FLOAT_PROBE", "SELECT CONVERT(varchar(30), CONVERT(float, 0.1))"
        )
        assert not source.hands_over("things", ["id", "f"])
        assert not source.hands_over("things", ["id", "r"])
        assert source.hands_over("things", ["id", "name"])
        monkeypatch.setattr("ferryman.connectors.sources.azure_sql._FLOAT_PROBE", "SELECT CONVERT(float, 'x', 3)")
        assert not source.hands_over("things", ["id", "f"])
    finally:
        source.close()


def test_no_page_is_asked_for_after_a_cancel(places, monkeypatch):
    # A cancel that comes while a page is gathered finds its statement closed, and the executor
    # looks only once a batch: the read stops itself before the next page.
    _, mssql_config, made = places
    _ms(mssql_config, f"CREATE TABLE {made['src']}.things (id int PRIMARY KEY, name nvarchar(20))")
    _ms(
        mssql_config,
        f"INSERT INTO {made['src']}.things SELECT TOP (25) ROW_NUMBER() OVER (ORDER BY (SELECT 1)), N'row' "
        "FROM sys.all_objects",
    )
    monkeypatch.setattr("ferryman.connectors.sources.azure_sql._BATCH_BYTES", 1)
    source = AzureSqlSource()
    source.connect({**mssql_config, "schema": made["src"], "page_size": 4})
    try:
        batches = source.extract_batches("things", ["id", "name"])
        assert next(batches).count == 4
        source.cancel()
        with pytest.raises(RuntimeError, match="The read was canceled"):
            next(batches)
        source.close()
        source.connect({**mssql_config, "schema": made["src"], "page_size": 4})
        assert sum(batch.count for batch in source.extract_batches("things", ["id", "name"])) == 25
    finally:
        source.close()


@pytest.fixture
def tracked(pg_config, mssql_config):
    # tempdb can't be change-tracked: a database of its own, as test_source_contract.py's.
    _ms(mssql_config, "IF DB_ID('dr_batches') IS NULL CREATE DATABASE dr_batches")
    config = {**mssql_config, "database": "dr_batches"}
    _ms(
        config,
        "IF CHANGE_TRACKING_CURRENT_VERSION() IS NULL ALTER DATABASE dr_batches "
        "SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 2 DAYS, AUTO_CLEANUP = ON)",
    )
    _ms(config, "ALTER DATABASE dr_batches SET ALLOW_SNAPSHOT_ISOLATION ON")
    tag = uuid.uuid4().hex[:10]
    made = {"src": f"src_{tag}", "by_records": f"by_records_{tag}", "by_batches": f"by_batches_{tag}"}
    for schema in made.values():
        _ms(config, f"CREATE SCHEMA {schema}")
    for way in ("by_records", "by_batches"):
        _pg(pg_config, f"CREATE SCHEMA {made[way]}")
    return pg_config, config, made


_FOLLOWED = {"read_strategy": ReadStrategy.CHANGE_TRACKING, "delete_strategy": DeleteStrategy.HARD_DELETE}


def _counts(run) -> tuple:
    return run.records_written, run.records_inserted, run.records_updated, run.records_deleted


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_change_reads_first_run_goes_by_batches_and_lands_as_its_records_land(session, tenant, tracked, into):
    # A change read with no version reads every row: by batches, into the rows its records
    # make, with the version its records save. The changes after it are records either way.
    _, config, made = tracked
    rows = _make_table(tracked, "things", _TYPES)
    table = f"{made['src']}.[things]"
    _ms(config, f"ALTER TABLE {table} ENABLE CHANGE_TRACKING")
    by_records = _pipeline(session, tenant, tracked, into, "by_records", "things", **_FOLLOWED)
    by_batches = _pipeline(session, tenant, tracked, into, "by_batches", "things", **_FOLLOWED)

    first_records, ways = _run(session, by_records, RecordsOnly)
    assert ways == {"records"} and first_records.status == RunStatus.SUCCEEDED, first_records.error_message
    first_batches, ways = _run(session, by_batches)
    assert first_batches.status == RunStatus.SUCCEEDED, first_batches.error_message
    assert ways == {"batches"}
    assert _counts(first_batches) == _counts(first_records) == (rows, rows, 0, 0)
    assert first_batches.checkpoint_data == first_records.checkpoint_data
    assert isinstance(first_batches.checkpoint_data["version"], int)
    assert _differing(tracked, into, "things", ["id", *_TYPES]) == []

    _ms(config, f"UPDATE {table} SET whole = 7 WHERE id = 1")
    _ms(config, f"DELETE FROM {table} WHERE id = 2")
    _ms(config, f"INSERT INTO {table} (id, whole) VALUES ({rows + 1}, 8)")
    next_records, ways = _run(session, by_records, RecordsOnly)
    assert ways == {"records"} and next_records.status == RunStatus.SUCCEEDED, next_records.error_message
    next_batches, ways = _run(session, by_batches)
    assert next_batches.status == RunStatus.SUCCEEDED, next_batches.error_message
    assert ways == {"records"}
    assert _counts(next_batches) == _counts(next_records) == (2, 1, 1, 1)
    assert next_batches.checkpoint_data == next_records.checkpoint_data
    assert _differing(tracked, into, "things", ["id", *_TYPES]) == []


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_change_reads_restart_by_batches_matches_the_rows_its_records_loaded(session, tenant, tracked, into):
    # A restart reads every row again and removes the rows the source no longer has: rows a
    # change read's records loaded are the same rows to its batches, which write nothing more.
    _, config, made = tracked
    rows = _make_table(tracked, "things", _TYPES)
    table = f"{made['src']}.[things]"
    _ms(config, f"ALTER TABLE {table} ENABLE CHANGE_TRACKING")
    pipeline = _pipeline(session, tenant, tracked, into, "by_batches", "things", **_FOLLOWED)
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message

    _ms(config, f"DELETE FROM {table} WHERE id = 2")
    session.execute(
        sa.update(Pipeline)
        .where(Pipeline.id == pipeline.id)
        .values(restart_from={"from": "start"}, restart_id=uuid.uuid4())
    )
    session.commit()
    session.refresh(pipeline)
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert (first.records_written, _counts(again)) == (rows, (0, 0, 0, 1))


def test_change_tracking_turned_off_is_refused_before_a_snapshot_by_batches(tracked):
    _, config, made = tracked
    _make_table(tracked, "things", {"whole": _TYPES["whole"]})
    source = AzureSqlSource()
    source.connect({**config, "schema": made["src"]})
    try:
        with pytest.raises(PipelineConfigError, match="change tracking"):
            list(source.extract_snapshot("things", ["id", "whole"], ChangeRead(slot="s", key_columns=["id"])))
        assert source.checkpoint() is None and not source.extracted_full_snapshot()
    finally:
        source.close()
