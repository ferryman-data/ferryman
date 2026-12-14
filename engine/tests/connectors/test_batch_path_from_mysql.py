import time as time_module
import uuid
from datetime import date, datetime, time, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa

from ferryman.connectors.base import ChangeRead, ServerText
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources import mysql
from ferryman.connectors.sources.mysql import MySqlSource, _Column, _highest
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.worker.executor import RunExecutor
from tests.connectors.test_batch_path_from_sqlserver import (
    _WAYS,
    CountedPostgres,
    CountedSqlServer,
    _column_types,
    _counts,
    _differing,
    _ms,
    _pg,
    _reason,
)
from tests.connectors.test_mysql_source import _run as _my
from tests.made import claimed_run

# A read goes from MySQL or MariaDB two ways: as records, each value a Python object PyMySQL's
# converters made, and as batches of the server's own text for each value, read on a connection
# whose driver converts nothing (MySqlSource.extract_batches), which the destination reads. The
# record path is the measure, as in test_batch_path.py: each type's values are loaded both ways,
# into PostgreSQL and into SQL Server, and the two tables must hold the same, or the two runs must
# be refused in the same words.

_TYPES = {
    "tiny": ("tinyint", ["-128", "127", "0"]),
    "flag": ("tinyint(1)", ["1", "0"]),
    "tiny_unsigned": ("tinyint unsigned", ["255", "0"]),
    "small": ("smallint", ["-32768", "32767"]),
    "small_unsigned": ("smallint unsigned", ["65535"]),
    "medium": ("mediumint", ["-8388608", "8388607"]),
    "whole": ("int", ["-2147483648", "2147483647", "0"]),
    "whole_unsigned": ("int unsigned", ["4294967295"]),
    "big": ("bigint", ["-9223372036854775808", "9223372036854775807"]),
    "big_unsigned": ("bigint unsigned", ["18446744073709551615", "0"]),
    "era": ("year", ["1901", "2155", "0"]),
    "exact": ("decimal(38,10)", ["1234567890123456789012345678.1234567890", "-0.0000000001", "0"]),
    "fraction": ("decimal(5,5)", ["0.5", "-0.99999", "0"]),
    "counted": ("decimal(18,0)", ["123456789012345678", "-1"]),
    "double_": (
        "double",
        [
            "0.1",
            "1e300",
            "-2.2250738585072014e-308",
            "1.7976931348623157e308",
            "0",
            "123456789.125",
            "1e22",
            "-0e0",
            "1e-7",
        ],
    ),
    "single": ("float", ["0.1", "3.40282e38", "1.17549e-38", "16777216", "-1.1", "0", "1e-7"]),
    "body": (
        "longtext",
        [
            "''",
            "' '",
            "'NULL'",
            "CONCAT('a', CHAR(9), 'b')",
            "CONCAT('a', CHAR(13), CHAR(10), 'b')",
            "CONCAT('back', CHAR(92), 'slash ', CHAR(92), 'N ', CHAR(92), 'x41')",
            "CONCAT(CHAR(34), 'quoted', CHAR(34), ', ', CHAR(39), 'single', CHAR(39))",
            "'Zoë 中文 😀'",
            "CONCAT('a', CHAR(0), 'b')",
            "REPEAT('wide ', 3000)",
        ],
    ),
    "note": ("text", ["'old text'", "''"]),
    "short": ("varchar(20)", ["''", "'twenty characters ok'", "'trailing  '", "CONCAT('a', CHAR(0), 'b')"]),
    "padded": ("char(5)", ["'ab'", "''", "'é'"]),
    "choice": ("enum('x','y','with,comma')", ["'x'", "'with,comma'"]),
    "choices": ("set('p','q')", ["'p,q'", "''", "'q'"]),
    "document": ("json", ['\'{"b": 1.0, "a": [1, "x", null], "c": "é"}\'', "'\"text\"'", "'12345678901234567890'"]),
    "day": ("date", ["'1000-01-01'", "'9999-12-31'", "'2024-02-29'"]),
    "moment": (
        "datetime(6)",
        ["'1000-01-01 00:00:00'", "'9999-12-31 23:59:59.999999'", "'2024-02-29 12:00:00.123456'"],
    ),
    "three": ("datetime(3)", ["'2024-02-29 12:00:00.123'", "'2024-02-29 12:00:00'"]),
    "seconds": ("datetime", ["'2024-02-29 12:00:00'", "'1500-06-15 00:00:00'"]),
    "instant": (
        "timestamp(6) NULL",
        ["'1970-01-01 00:00:01'", "'2038-01-19 03:14:07.999999'", "'2024-02-29 12:00:00.123456'"],
    ),
    "instant_none": ("timestamp NULL", ["'2024-02-29 12:00:00'"]),
    "clock": ("time(6)", ["'23:59:59.999999'", "'00:00:00'", "'12:34:56.123456'"]),
    "clock_none": ("time", ["'01:02:03'"]),
    "span": ("time", ["'-838:59:59'", "'838:59:59'", "'24:00:00'", "'-00:00:01'", "'23:59:59'"]),
    "span_digits": ("time(6)", ["'24:00:00'", "'-00:00:01.5'", "'838:59:59.000000'", "'23:59:59.5'", "'00:00:00'"]),
    "bytes_": ("varbinary(10)", ["X'00FF'", "X''", "X'DEADBEEF'"]),
    "many_bytes": ("longblob", ["X'01'", "X''", "REPEAT('z', 9000)"]),
    "fixed_bytes": ("binary(4)", ["X'01'", "X'00000000'"]),
    "shape": ("geometry", ["ST_GeomFromText('POINT(1 2)')", "ST_GeomFromText('LINESTRING(0 0, 1 1)')"]),
    "bits": ("bit(10)", ["b'1010'", "b'0'", "b'1111111111'"]),
}
# No text a destination reads as the record's bytes: these keep their table on records.
_ON_RECORDS = {"bits"}
# What only a lenient sql_mode stores, and no Python date holds.
_ZEROS = {
    "no_day": ("date", ["'0000-00-00'", "'2024-00-00'"]),
    "no_moment": ("datetime", ["'0000-00-00 00:00:00'"]),
    "no_instant": ("timestamp NULL", ["'0000-00-00 00:00:00'"]),
}


class RecordsOnly(MySqlSource):
    batch_text = None


@pytest.fixture(params=["mysql", "mariadb"])
def places(request, pg_config, mssql_config):
    config = request.getfixturevalue(f"{request.param}_config")
    tag = uuid.uuid4().hex[:10]
    made = {"by_records": f"by_records_{tag}", "by_batches": f"by_batches_{tag}", "mysql": config}
    for way in ("by_records", "by_batches"):
        _pg(pg_config, f"CREATE SCHEMA {made[way]}")
        _ms(mssql_config, f"CREATE SCHEMA {made[way]}")
    return pg_config, mssql_config, made


@pytest.fixture
def mysql_places(pg_config, mssql_config, mysql_config):
    tag = uuid.uuid4().hex[:10]
    made = {"by_records": f"by_records_{tag}", "by_batches": f"by_batches_{tag}", "mysql": mysql_config}
    for way in ("by_records", "by_batches"):
        _pg(pg_config, f"CREATE SCHEMA {made[way]}")
        _ms(mssql_config, f"CREATE SCHEMA {made[way]}")
    return pg_config, mssql_config, made


def _make_table(places, table: str, columns: dict, mode: str | None = None) -> int:
    config = places[2]["mysql"]
    defs = ", ".join(f"`{name}` {kind}" for name, (kind, _) in columns.items())
    statements = [(f"CREATE TABLE `{table}` (id int PRIMARY KEY, {defs})",)]
    if mode is not None:
        statements.insert(0, (f"SET SESSION sql_mode = '{mode}'",))
    row = 0
    for name, (_, listed) in columns.items():
        for value in listed:
            row += 1
            statements.append((f"INSERT INTO `{table}` (id, `{name}`) SELECT {row}, {value}",))
    statements.append((f"INSERT INTO `{table}` (id) VALUES ({row + 1})",))
    _my(config, *statements)
    return row + 1


def _pipeline(session, tenant, places, into: str, way: str, stream: str, **more):
    pg_config, mssql_config, made = places
    source = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"source {uuid.uuid4().hex[:6]}",
        connector="mysql",
        config=dict(made["mysql"]),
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


def _run(session, pipeline, source=MySqlSource):
    registry = ConnectorRegistry()
    registry.register_source(source)
    registry.register_destination(CountedPostgres)
    registry.register_destination(CountedSqlServer)
    _WAYS.clear()
    run = claimed_run(session, pipeline)
    RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=7).execute(run.id)
    session.refresh(run)
    return run, set(_WAYS)


def _lands_the_same(session, tenant, places, into: str, table: str, columns: dict, mode=None, **settings):
    made = places[2]
    rows = _make_table(places, table, columns, mode)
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
def test_each_type_lands_as_the_record_path_lands_it(session, tenant, mysql_places, into, name):
    kind, values = _TYPES[name]
    landed, ways = _lands_the_same(session, tenant, mysql_places, into, "every", {name: (kind, values)})
    outcomes = [landed]
    if not landed:
        # A value the destination refuses fails its whole run: each value then alone, so one
        # refusal doesn't stand in for the values beside it.
        for n, value in enumerate(values):
            one, _ = _lands_the_same(session, tenant, mysql_places, into, f"one_{n}", {name: (kind, [value])})
            outcomes.append(one)

    assert ways == ({"records"} if name in _ON_RECORDS else {"batches"})
    assert any(outcomes)


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
@pytest.mark.parametrize("name", sorted(_ZEROS))
def test_a_date_no_calendar_has_ends_as_its_record_ends(session, tenant, mysql_places, into, name):
    kind, values = _ZEROS[name]
    for n, value in enumerate(values):
        _, ways = _lands_the_same(session, tenant, mysql_places, into, f"zero_{n}", {name: (kind, [value])}, mode="")
        assert ways == {"batches"}


def _handed_over(columns: dict) -> dict:
    return {name: column for name, column in columns.items() if name not in _ON_RECORDS | {"span", "span_digits"}}


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(session, tenant, places, into):
    # What every rule of the batch path comes to: rows an earlier version loaded by records are
    # the same rows to a run by batches, so it writes nothing. From MySQL and from MariaDB.
    rows = _make_table(places, "things", _handed_over(_TYPES))
    pipeline = _pipeline(session, tenant, places, into, "by_batches", "things")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    assert ways == {"batches"}
    assert (first.records_written, again.records_written) == (rows, 0)


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_mariadbs_own_types_land_as_the_record_path_lands_them(session, tenant, pg_config, mssql_config, into, request):
    tag = uuid.uuid4().hex[:10]
    made = {
        "by_records": f"by_records_{tag}",
        "by_batches": f"by_batches_{tag}",
        "mysql": request.getfixturevalue("mariadb_config"),
    }
    for way in ("by_records", "by_batches"):
        _pg(pg_config, f"CREATE SCHEMA {made[way]}")
        _ms(mssql_config, f"CREATE SCHEMA {made[way]}")
    columns = {
        "ref": ("uuid", ["'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'", "'00000000-0000-0000-0000-000000000000'"]),
        "document": ("json", ['\'{"b": 1.0,  "a": [1, "x"]}\'']),
    }
    landed, ways = _lands_the_same(session, tenant, (pg_config, mssql_config, made), into, "things", columns)

    assert landed and ways == {"batches"}


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_key_of_each_kind_matches_the_rows_loaded_by_records(session, tenant, places, into):
    # A key is where a value landed another way costs most: a second row for the key.
    config = places[2]["mysql"]
    keys = {
        "by_time": ("datetime(6)", "'2024-02-29 12:00:00.999999'"),
        "by_instant": ("timestamp(6)", "'2024-02-29 12:00:00.999999'"),
        "by_name": ("varchar(50)", "'Zoë 中文 😀'"),
        "by_number": ("decimal(20,5)", "-123456789012345.12345"),
        "by_unsigned": ("bigint unsigned", "18446744073709551615"),
        "by_day": ("date", "'1000-01-01'"),
        "by_bytes": ("varbinary(8)", "X'00FF10'"),
        "by_clock": ("time(6)", "'12:34:56.999999'"),
    }
    for table, (kind, value) in keys.items():
        _my(
            config,
            (f"CREATE TABLE {table} (id {kind} NOT NULL PRIMARY KEY, n int)",),
            (f"INSERT INTO {table} (id, n) SELECT {value}, 1",),
        )
        pipeline = _pipeline(session, tenant, places, into, "by_batches", table)
        first, ways = _run(session, pipeline, RecordsOnly)
        assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, (table, first.error_message)
        again, ways = _run(session, pipeline)

        assert again.status == RunStatus.SUCCEEDED, (table, again.error_message)
        assert ways == {"batches"}, table
        assert (first.records_written, again.records_written) == (1, 0), table


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
@pytest.mark.parametrize(
    "kind, values",
    [
        ("datetime(6)", ["'2024-01-01 00:00:00.123456'", "'2024-01-03'", "'2024-01-02 00:00:00.999999'"]),
        ("timestamp(6) NULL", ["'2024-01-01 00:00:00.5'", "'2024-01-03 10:00:00'", "'2024-01-02'"]),
        ("time(6)", ["'01:00:00'", "'23:59:59.999999'", "'12:00:00'"]),
        ("bigint", ["1", "50", "7"]),
        ("bigint unsigned", ["1", "18446744073709551615", "7"]),
        ("date", ["'2024-01-01'", "'2024-03-01'", "'2024-02-01'"]),
        ("decimal(12,2)", ["1.50", "100.25", "99.99"]),
        ("varchar(10)", ["'a'", "'c'", "'b'"]),
    ],
)
def test_an_incremental_read_saves_the_watermark_the_record_path_saves(
    session, tenant, mysql_places, into, kind, values
):
    # Both ways read the same rows and keep the same watermark, on the first read and on the
    # next, which takes only the rows past it.
    config = mysql_places[2]["mysql"]
    _my(
        config,
        (f"CREATE TABLE things (id int PRIMARY KEY, n int, at {kind})",),
        *[(f"INSERT INTO things (id, n, at) SELECT {i + 1}, {i}, {value}",) for i, value in enumerate(values)],
        ("INSERT INTO things (id, n) VALUES (4, 3)",),
    )
    settings = {"read_strategy": ReadStrategy.INCREMENTAL, "read_config": {"cursor_column": "at"}}
    by_records = _pipeline(session, tenant, mysql_places, into, "by_records", "things", **settings)
    by_batches = _pipeline(session, tenant, mysql_places, into, "by_batches", "things", **settings)

    first, ways = _run(session, by_records, RecordsOnly)
    assert first.status == RunStatus.SUCCEEDED and ways == {"records"}, first.error_message
    second, ways = _run(session, by_batches)
    assert second.status == RunStatus.SUCCEEDED and ways == {"batches"}, second.error_message
    assert first.records_written == second.records_written == 4
    assert first.checkpoint_data == second.checkpoint_data
    assert first.checkpoint_data

    _my(config, ("UPDATE things SET n = 10 WHERE id = 2",))
    third, ways = _run(session, by_records, RecordsOnly)
    fourth, ways = _run(session, by_batches)
    assert third.status == fourth.status == RunStatus.SUCCEEDED, (third.error_message, fourth.error_message)
    assert ways == {"batches"}
    assert third.records_extracted == fourth.records_extracted
    assert third.records_written == fourth.records_written
    assert third.checkpoint_data == fourth.checkpoint_data
    assert _differing(mysql_places, into, "things", ["id", "n", "at"]) == []


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_only_the_copied_columns_are_read(session, tenant, mysql_places, into):
    made = mysql_places[2]
    _my(
        made["mysql"],
        ("CREATE TABLE things (id int PRIMARY KEY, kept varchar(20), left_out bit(4))",),
        ("INSERT INTO things VALUES (1, 'a', b'1'), (2, 'b', NULL)",),
    )
    pipeline = _pipeline(
        session, tenant, mysql_places, into, "by_batches", "things", read_config={"columns": ["id", "kept"]}
    )
    run, ways = _run(session, pipeline)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert ways == {"batches"}
    assert [name for name, *_ in _column_types(mysql_places, into, made["by_batches"], "things")] == [
        "_extracted_at",
        "id",
        "kept",
    ]


def _source(config) -> MySqlSource:
    source = MySqlSource()
    source.connect(config)
    return source


def test_a_value_the_view_cant_convert_is_refused_by_its_error_number_never_its_value(mysql_config):
    _my(
        mysql_config,
        ("CREATE TABLE base (id int NOT NULL PRIMARY KEY, n varchar(20))",),
        ("INSERT INTO base VALUES (1, '12'), (2, 'secret-value')",),
        ("CREATE VIEW things AS SELECT id, JSON_EXTRACT(n, '$') AS n FROM base",),
    )
    by_records, by_batches = _source(mysql_config), _source(mysql_config)
    try:
        with pytest.raises(Exception) as as_records:
            list(by_records.extract("things", None))
        with pytest.raises(Exception) as refused:
            list(by_batches.extract_batches("things", ["id", "n"]))
    finally:
        by_records.close()
        by_batches.close()

    assert "secret-value" not in str(refused.value)
    assert str(refused.value) == str(as_records.value)
    assert str(refused.value).startswith("Reading things failed")
    assert refused.value.__cause__ is None


def test_batches_are_string_columns_of_whole_fetches_gathered_to_a_batchs_size(mysql_config, monkeypatch):
    _my(
        mysql_config,
        ("CREATE TABLE things (id int PRIMARY KEY, name varchar(20), raw varbinary(4))",),
        *[(f"INSERT INTO things VALUES ({i}, 'row', X'0A{i:02X}')",) for i in range(1, 26)],
    )
    monkeypatch.setattr(mysql, "_TEXT_FETCH_SIZE", 4)
    monkeypatch.setattr(mysql, "_BATCH_BYTES", 100)
    source = _source(mysql_config)
    try:
        batches = list(source.extract_batches("things", ["id", "name", "raw"]))
    finally:
        source.close()

    ids = [int(i) for batch in batches for i in batch.rows.column("id").to_pylist()]
    assert ids == list(range(1, 26))
    assert batches[0].rows.column("raw").to_pylist()[0] == "0A01"
    assert all(batch.text == "mysql" for batch in batches)
    assert all(batch.count % 4 == 0 for batch in batches[:-1]) and len(batches) > 1
    assert {str(kind) for batch in batches for kind in batch.rows.schema.types} == {"string"}


def test_a_type_with_no_text_keeps_its_table_on_records(mysql_config):
    _my(mysql_config, ("CREATE TABLE things (id int PRIMARY KEY, name varchar(20), doc json, bits bit(4), at date)",))
    source = _source(mysql_config)
    try:
        assert source.hands_over("things", ["id", "name", "doc", "at"])
        assert not source.hands_over("things", ["id", "bits"])
        assert not source.hands_over("things", ["id", "gone"])
        assert source.carried_as_text("things", ["id", "name", "doc", "at"]) == {"name", "doc"}
    finally:
        source.close()


def test_a_read_by_batches_is_in_utc_whatever_the_servers_zone(mysql_config):
    _my(
        mysql_config,
        ("SET SESSION time_zone = '+05:00'",),
        ("CREATE TABLE things (id int PRIMARY KEY, at timestamp NULL, local datetime)",),
        ("INSERT INTO things VALUES (1, '2026-01-02 08:00:00', '2026-01-02 08:00:00')",),
    )
    source = _source(mysql_config)
    try:
        [batch] = source.extract_batches("things", ["id", "at", "local"])
    finally:
        source.close()

    assert batch.rows.to_pylist() == [{"id": "1", "at": "2026-01-02 03:00:00", "local": "2026-01-02 08:00:00"}]


@pytest.mark.parametrize("first_is_gone", [False, True])
def test_a_cancel_stops_a_read_by_batches(mysql_config, first_is_gone):
    _my(
        mysql_config,
        ("CREATE TABLE things (id int PRIMARY KEY, name varchar(20))",),
        ("INSERT INTO things VALUES (1, 'a')",),
        ("CREATE VIEW slow AS SELECT id, name, SLEEP(30) AS waited FROM things",),
    )
    source = _source(mysql_config)
    try:
        import threading

        def cancel():
            if first_is_gone:
                # The first connection idles while the second reads, and the server may close it.
                _my(mysql_config, (f"KILL {int(source._thread_id)}",))
            try:
                source.cancel()
            except Exception:
                pass

        threading.Timer(1.0, cancel).start()
        started = datetime.now(timezone.utc)
        try:
            read = list(source.extract_batches("slow", ["id", "name", "waited"]))
        except Exception:
            read = None
        took = (datetime.now(timezone.utc) - started).total_seconds()
    finally:
        source.close()

    assert took < 20
    # MySQL ends a killed SLEEP with 1 and no error; MariaDB fails the query.
    assert read is None or read[0].rows.column("waited").to_pylist() == ["1"]


def test_a_cancel_while_the_batch_connection_opens_starts_no_query(mysql_config, mocker):
    _my(
        mysql_config,
        ("CREATE TABLE things (id int PRIMARY KEY, name varchar(20))",),
        ("INSERT INTO things VALUES (1, 'a')",),
        ("CREATE VIEW slow AS SELECT id, name, SLEEP(30) AS waited FROM things",),
    )
    source = _source(mysql_config)
    opening = source._text_connection

    def canceled_meanwhile():
        # The cancel ends before the connection has a thread id to name.
        source.cancel()
        return opening()

    mocker.patch.object(source, "_text_connection", side_effect=canceled_meanwhile)
    try:
        started = datetime.now(timezone.utc)
        with pytest.raises(RuntimeError, match="canceled"):
            list(source.extract_batches("slow", ["id", "name", "waited"]))
        took = (datetime.now(timezone.utc) - started).total_seconds()
    finally:
        source.close()

    assert took < 20


def _column(data_type: str, column_type: str | None = None) -> _Column:
    return _Column("c", data_type, column_type or data_type, None, None, None, True)


def test_the_highest_cursor_is_a_records_value_and_the_first_of_those_that_compare_alike():
    import pymysql.converters
    from pymysql.constants import FIELD_TYPE

    decoders = pymysql.converters.decoders
    moment = _column("datetime", "datetime(6)")
    first = _highest(
        None, ["2024-01-01 00:00:00.000001", None, "2024-01-01 00:00:00"], moment, decoders[FIELD_TYPE.DATETIME]
    )
    assert first == datetime(2024, 1, 1, 0, 0, 0, 1)
    assert _highest(first, ["2024-01-01 00:00:00.000001"], moment, decoders[FIELD_TYPE.DATETIME]) is first
    assert _highest(first, [None], moment, decoders[FIELD_TYPE.DATETIME]) is first
    assert _highest(None, ["0000-00-00 00:00:00"], moment, decoders[FIELD_TYPE.DATETIME]) is None
    assert _highest(None, ["2024-01-01 00:00:00"], _column("timestamp"), decoders[FIELD_TYPE.TIMESTAMP]) == datetime(
        2024, 1, 1, tzinfo=timezone.utc
    )
    assert _highest(None, ["2024-01-01", "2023-01-01"], _column("date"), decoders[FIELD_TYPE.DATE]) == date(2024, 1, 1)
    clock = _column("time")
    assert _highest(None, ["-01:00:00", "12:00:00", "25:00:00"], clock, decoders[FIELD_TYPE.TIME]) == time(12)
    assert not isinstance(_highest(None, ["25:00:00"], clock, decoders[FIELD_TYPE.TIME]), ServerText)
    assert _highest(5, ["3", None, "9", "9"], _column("int"), decoders[FIELD_TYPE.LONG]) == 9
    unsigned = _Column("c", "bigint", "bigint unsigned", None, 20, 0, True)
    assert _highest(None, ["18446744073709551615"], unsigned, decoders[FIELD_TYPE.LONGLONG]) == Decimal(
        18446744073709551615
    )
    assert _highest(None, ["1.50", "10.25"], _column("decimal"), decoders[FIELD_TYPE.NEWDECIMAL]) == Decimal("10.25")
    assert _highest(None, ["b", "a"], _column("varchar"), decoders.get(FIELD_TYPE.VAR_STRING)) == "b"
    assert _highest(None, ["00FF", "0100"], _column("varbinary"), None) == b"\x01\x00"


_FOLLOWED = {"read_strategy": ReadStrategy.CDC, "delete_strategy": DeleteStrategy.HARD_DELETE}


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_change_reads_first_run_goes_by_batches_and_lands_as_its_records_land(session, tenant, places, into):
    # A change read with no place in the binary log reads every row: by batches, into the rows
    # its records make, with the place its records save. The changes after it are records.
    config = places[2]["mysql"]
    columns = _handed_over(_TYPES)
    rows = _make_table(places, "things", columns)
    by_records = _pipeline(session, tenant, places, into, "by_records", "things", **_FOLLOWED)
    by_batches = _pipeline(session, tenant, places, into, "by_batches", "things", **_FOLLOWED)

    first_records, ways = _run(session, by_records, RecordsOnly)
    assert ways == {"records"} and first_records.status == RunStatus.SUCCEEDED, first_records.error_message
    first_batches, ways = _run(session, by_batches)
    assert first_batches.status == RunStatus.SUCCEEDED, first_batches.error_message
    assert ways == {"batches"}
    assert _counts(first_batches) == _counts(first_records) == (rows, rows, 0, 0)
    assert first_batches.checkpoint_data == first_records.checkpoint_data
    assert set(first_batches.checkpoint_data) == {"file", "pos", "server"}
    assert _differing(places, into, "things", ["id", *columns]) == []

    _my(
        config,
        ("UPDATE `things` SET whole = 7 WHERE id = 1",),
        ("DELETE FROM `things` WHERE id = 2",),
        (f"INSERT INTO `things` (id, whole) VALUES ({rows + 1}, 8)",),
    )
    next_records, ways = _run(session, by_records, RecordsOnly)
    assert ways == {"records"} and next_records.status == RunStatus.SUCCEEDED, next_records.error_message
    next_batches, ways = _run(session, by_batches)
    assert next_batches.status == RunStatus.SUCCEEDED, next_batches.error_message
    assert ways == {"records"}
    assert _counts(next_batches) == _counts(next_records) == (2, 1, 1, 1)
    assert next_batches.checkpoint_data == next_records.checkpoint_data
    assert _differing(places, into, "things", ["id", *columns]) == []


@pytest.mark.parametrize("into", ["postgres", "azuresql"])
def test_a_change_reads_restart_by_batches_matches_the_rows_its_records_loaded(session, tenant, places, into):
    # A restart reads every row again and removes the rows the source no longer has: rows a
    # change read's records loaded are the same rows to its batches, which write nothing more.
    config = places[2]["mysql"]
    rows = _make_table(places, "things", _handed_over(_TYPES))
    pipeline = _pipeline(session, tenant, places, into, "by_batches", "things", **_FOLLOWED)
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message

    _my(config, ("DELETE FROM `things` WHERE id = 2",))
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


def test_changes_logged_while_the_snapshot_is_read_follow_its_batches_as_records(session, tenant, mysql_places):
    # The place is taken before the rows: a change made while they are read is in the log past
    # it, and comes after the batches as a record, which is the newer of the two for its key.
    config = mysql_places[2]["mysql"]
    _make_table(mysql_places, "things", {"whole": _TYPES["whole"]})

    class ChangedMeanwhile(MySqlSource):
        def _text_batches(self, stream, columns, read):
            yield from super()._text_batches(stream, columns, read)
            _my(config, ("UPDATE `things` SET whole = 7 WHERE id = 1",), ("DELETE FROM `things` WHERE id = 2",))

    pipeline = _pipeline(session, tenant, mysql_places, "postgres", "by_batches", "things", **_FOLLOWED)
    first, ways = _run(session, pipeline, ChangedMeanwhile)

    assert first.status == RunStatus.SUCCEEDED, first.error_message
    assert ways == {"batches", "records"}
    made = mysql_places[2]
    landed = _pg(mysql_places[0], f'SELECT id, whole FROM {made["by_batches"]}."things" ORDER BY id')
    assert landed == [(1, 7), (3, 0), (4, None)]
    again, ways = _run(session, pipeline)
    assert again.status == RunStatus.SUCCEEDED and _counts(again) == (0, 0, 0, 0), again.error_message


def test_a_snapshot_longer_than_the_servers_idle_time_keeps_its_first_connection(mysql_config, monkeypatch):
    # The first connection waits while the batch connection reads the rows, and reads the log's
    # end after them: a server that closes a session idle for wait_timeout must not close it.
    _my(mysql_config, ("CREATE TABLE slow (id int PRIMARY KEY, n int)",))
    _my(mysql_config, ("INSERT INTO slow VALUES (1, 1), (2, 2), (3, 3), (4, 4)",))
    monkeypatch.setattr(mysql, "_TEXT_FETCH_SIZE", 1)
    monkeypatch.setattr(mysql, "_BATCH_BYTES", 1)
    source = _source(mysql_config)
    try:
        with source._conn.cursor() as cur:
            cur.execute("SET SESSION wait_timeout = 3")
        read = ChangeRead(slot=f"dr_slot_{uuid.uuid4().hex}", key_columns=["id"])
        counts = []
        for batch in source.extract_snapshot("slow", ["id", "n"], read):
            counts.append(batch.count)
            time_module.sleep(1.5)
        assert counts == [1, 1, 1, 1]
        assert set(source.checkpoint()) == {"file", "pos", "server"}
    finally:
        source.close()
