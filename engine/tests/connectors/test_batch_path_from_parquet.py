import io
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import psycopg2
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ferryman.connectors import folder_source
from ferryman.connectors.destinations.azure_sql import AzureSqlDestination
from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.folder_source import _column_text, _instant_text, _plain_decimal
from ferryman.connectors.registry import ConnectorRegistry
from ferryman.connectors.sources.azure_blob import AzureBlobSource
from ferryman.db.models.connection import Connection
from ferryman.db.models.pipeline import Pipeline
from ferryman.enums import DeleteStrategy, PipelineStatus, ReadStrategy, RunStatus, ScheduleType, WriteMode
from ferryman.records import Batch
from ferryman.worker.executor import RunExecutor
from tests.connectors.test_azure_blob import NOW, SAS, storage  # noqa: F401 (a fixture)
from tests.made import accept_found_loss, claimed_run

# A folder's Parquet files go two ways: as records, each value a Python object Arrow made, and as
# batches of text in the forms a PostgreSQL server writes, made by Arrow from the file's own
# values (folder_source._server_text). The record path is the measure, as in test_batch_path.py:
# each type's values are loaded both ways, into PostgreSQL and into SQL Server, and the two tables
# must hold the same, or the two runs must end the same way.

_US = pa.timestamp("us")
_TYPES = {
    "tiny": pa.array([-128, 127, 0], pa.int8()),
    "small": pa.array([-32768, 32767], pa.int16()),
    "whole": pa.array([-(2**31), 2**31 - 1, 0], pa.int32()),
    "big": pa.array([-(2**63), 2**63 - 1], pa.int64()),
    "byte": pa.array([0, 255], pa.uint8()),
    "unsigned_small": pa.array([0, 65535], pa.uint16()),
    "unsigned": pa.array([0, 2**32 - 1], pa.uint32()),
    "unsigned_big": pa.array([0, 2**64 - 1], pa.uint64()),
    "truth": pa.array([True, False]),
    "exact": pa.array(
        [
            Decimal("1234567890123456789012345678.1234567890"),
            Decimal("-0.0000000001"),
            Decimal("0E-10"),
            Decimal("-0.0000001234"),
            Decimal("-99999999999999999999.9999999999"),
        ],
        pa.decimal128(38, 10),
    ),
    "price": pa.array(
        [Decimal("1.50"), Decimal("-0.05"), Decimal("0.00"), Decimal("9999999999.99")], pa.decimal128(12, 2)
    ),
    "counted": pa.array([Decimal("123456789012345678"), Decimal("-1"), Decimal("0")], pa.decimal128(18, 0)),
    "fraction": pa.array([Decimal("0.50000"), Decimal("-0.99999"), Decimal("0.00001")], pa.decimal128(5, 5)),
    "wide": pa.array([Decimal("1.5"), Decimal("-" + "9" * 49 + ".5")], pa.decimal256(50, 1)),
    "double": pa.array(
        [0.1, 1e300, -2.2250738585072014e-308, 5e-324, 1.7976931348623157e308, 0.0, -0.0, 123456789.125, 1e22, 1e-7]
    ),
    "not_numbers": pa.array([float("nan"), float("inf"), float("-inf"), 1.5]),
    "single": pa.array([0.1, 3.4028234663852886e38, 1.1754943508222875e-38, 16777216.0, -1.1, 0.0], pa.float32()),
    "single_not_numbers": pa.array([float("nan"), float("inf"), 2.5], pa.float32()),
    "day": pa.array([date(1, 1, 1), date(9999, 12, 31), date(2024, 2, 29), date(1969, 12, 31)], pa.date32()),
    "day_past_python": pa.array([3_000_000, 0], pa.date32()),
    "moment": pa.array(
        [
            datetime(1, 1, 1),
            datetime(9999, 12, 31, 23, 59, 59, 999999),
            datetime(2024, 2, 29, 12, 0, 0, 123000),
            datetime(2024, 2, 29, 12, 0, 0),
            datetime(1969, 12, 31, 23, 59, 59, 5),
            datetime(2024, 2, 29, 12, 0, 10),
        ],
        _US,
    ),
    "moment_nanos": pa.array([1, -1, -1001, 1999, 1_709_208_000_123_456_789], pa.timestamp("ns")),
    "moment_millis": pa.array([0, 1, -1, 1_709_208_000_120], pa.timestamp("ms")),
    "moment_seconds": pa.array([0, -1, 1_709_208_000], pa.timestamp("s")),
    "moment_past_python": pa.array([253402300800000000, 0], _US),
    "instant": pa.array(
        [
            datetime(2024, 2, 29, 12, 0, 0, 123456),
            datetime(1, 1, 1),
            datetime(2024, 2, 29, 12, 0, 0),
            datetime(9999, 12, 31, 23, 59, 59, 999999),
        ],
        pa.timestamp("us", "UTC"),
    ),
    "instant_nanos": pa.array([1, -1, 1_709_208_000_999_999_999], pa.timestamp("ns", "UTC")),
    "instant_offset": pa.array([datetime(2024, 2, 29, 12, 0, 0, 123456)], pa.timestamp("us", "+00:00")),
    "instant_elsewhere": pa.array(
        [datetime(2024, 2, 29, 12, 0, 0, 123456), datetime(2024, 7, 1)], pa.timestamp("us", "Asia/Kolkata")
    ),
    "clock": pa.array([time(23, 59, 59, 999999), time(0, 0), time(12, 34, 56, 120000)], pa.time64("us")),
    "clock_nanos": pa.array([1, 1999, 86_399_999_999_999], pa.time64("ns")),
    "clock_millis": pa.array([1, 86_399_999], pa.time32("ms")),
    "clock_seconds": pa.array([1, 86_399], pa.time32("s")),
    "body": pa.array(
        [
            "",
            " ",
            "NULL",
            "a\tb",
            "a\r\nb",
            "back\\slash \\N \\x41",
            "\"quoted\", 'single'",
            "Zoë 中文 😀",
            "wide " * 3000,
        ]
    ),
    "body_with_nul": pa.array(["a\x00b", "plain"]),
    "long_body": pa.array(["x", ""], pa.large_string()),
    "coded": pa.array(["a", "b", "a", "a"]).dictionary_encode(),
    "bytes_": pa.array([b"\x00\xff", b"", b"\xde\xad\xbe\xef"], pa.binary()),
    "many_bytes": pa.array([b"\x01", b"", b"z" * 9000], pa.large_binary()),
    "fixed_bytes": pa.array([b"\x01\x02\x03\x04", b"\x00\x00\x00\x00"], pa.binary(4)),
    "nothing": pa.nulls(2),
    "listed": pa.array([[1, 2], [], None, [3]], pa.list_(pa.int64())),
    "shaped": pa.array(
        [{"a": 1, "b": "x"}, {"a": None, "b": None}], pa.struct([("a", pa.int64()), ("b", pa.string())])
    ),
    "span": pa.array([timedelta(seconds=1), timedelta(days=2)], pa.duration("us")),
}
# The columns the folder has no text for: every such file's rows go as records.
_ON_RECORDS = {
    "day_past_python",
    "moment_past_python",
    "instant_elsewhere",
    "body_with_nul",
    "listed",
    "shaped",
    "span",
}
# Bytes into SQL Server: a table with them is staged by records until that destination reads hex.
_ON_RECORDS_INTO_SQL_SERVER: set[str] = set()


class RecordsOnly(AzureBlobSource):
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


def _pg(pg_config, statement: str, params=None) -> list:
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(statement, params)
        rows = cur.fetchall() if cur.description else []
    conn.close()
    return rows


def _ms(mssql_config, statement: str, *params) -> list:
    from tests.connectors.test_azure_sql_destination import _connect

    conn = _connect(mssql_config)
    cur = conn.cursor()
    cur.execute(statement, *params)
    rows = [tuple(r) for r in cur.fetchall()] if cur.description else []
    conn.close()
    return rows


@pytest.fixture(params=["postgres", "azuresql"])
def places(request, storage):  # noqa: F811 (the fixture)
    # Where the two ways write: a schema for each, in PostgreSQL or in SQL Server.
    into = request.param
    config = request.getfixturevalue("pg_config" if into == "postgres" else "mssql_config")
    tag = uuid.uuid4().hex[:10]
    made = {"by_records": f"by_records_{tag}", "by_batches": f"by_batches_{tag}"}
    for schema in made.values():
        (_pg if into == "postgres" else _ms)(config, f"CREATE SCHEMA {schema}")
    return into, config, made, storage


def _put(storage, name: str, table: pa.Table, modified=NOW - timedelta(hours=1), **kwargs) -> None:  # noqa: F811
    out = io.BytesIO()
    pq.write_table(table, out, **kwargs)
    storage.put(name, out.getvalue(), modified)


def _pipeline(session, tenant, places, way: str, stream: str = "facts", options=None, **more):
    into, config, made, _ = places
    source = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"source {uuid.uuid4().hex[:6]}",
        connector="azureblob",
        config={"account": "acct", "container": "data", "sas_token": SAS},
    )
    destination = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"destination {uuid.uuid4().hex[:6]}",
        connector=into,
        config={**config, "schema": made[way]},
    )
    session.add_all([source, destination])
    session.flush()
    read_config = {"options": {"file_format": "parquet", **(options or {})}, **more.pop("read_config", {})}
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=f"{stream} {way} {uuid.uuid4().hex[:6]}",
        source_config_id=source.id,
        destination_config_id=destination.id,
        stream=stream,
        primary_key_columns=["_file", "_file_row"],
        delete_strategy=DeleteStrategy.IGNORE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
        read_config=read_config,
        **{"read_strategy": ReadStrategy.FULL_LOAD, "write_mode": WriteMode.MERGE, **more},
    )
    session.add(pipeline)
    session.flush()
    return pipeline


def _run(session, pipeline, source=AzureBlobSource):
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


def _differing(places, table: str, columns) -> list:
    # The file, row and column of every value the two final tables don't hold alike, a NULL
    # against a value included: in SQL Server by their bytes, in PostgreSQL by the text it writes.
    into, config, made, _ = places
    found = []
    for column in columns:
        if into == "postgres":
            r, b = (f'{made[way]}."{table}"' for way in ("by_records", "by_batches"))
            rows = _pg(
                config,
                f"SELECT COALESCE(r._file, b._file), COALESCE(r._file_row, b._file_row) FROM {r} r FULL JOIN {b} b "
                f"ON r._file = b._file AND r._file_row = b._file_row WHERE r._file IS NULL OR b._file IS NULL "
                f'OR r."{column}"::text IS DISTINCT FROM b."{column}"::text',
            )
        else:
            r, b = (f"{made[way]}.[{table}]" for way in ("by_records", "by_batches"))
            c = f"[{column}]"
            rows = _ms(
                config,
                f"SELECT COALESCE(r._file, b._file), COALESCE(r._file_row, b._file_row) FROM {r} r FULL JOIN {b} b "
                f"ON r._file = b._file AND r._file_row = b._file_row WHERE r._file IS NULL OR b._file IS NULL "
                f"OR (r.{c} IS NULL AND b.{c} IS NOT NULL) OR (r.{c} IS NOT NULL AND b.{c} IS NULL) "
                f"OR CONVERT(varbinary(max), r.{c}) <> CONVERT(varbinary(max), b.{c})",
            )
        found += [(*key, column) for key in rows]
    return found


def _column_types(places, schema: str, table: str) -> list:
    into, config, _, _ = places
    if into == "postgres":
        return _pg(
            config,
            "SELECT a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull FROM pg_attribute a "
            "WHERE a.attrelid = %s::regclass AND a.attnum > 0 ORDER BY a.attname",
            (f'{schema}."{table}"',),
        )
    return _ms(
        config,
        "SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.collation_name, "
        "c.is_nullable FROM sys.columns c WHERE c.object_id = OBJECT_ID(?) ORDER BY c.name",
        f"{schema}.{table}",
    )


def _lands_the_same(session, tenant, places, stream: str = "facts", columns=None, **settings):
    # Both ways succeed and hold the same, or both end the same way. Which of the two, and how the
    # batches' run staged its rows.
    made = places[2]
    by_records, ways = _run(session, _pipeline(session, tenant, places, "by_records", stream, **settings), RecordsOnly)
    assert ways <= {"records"}
    by_batches, ways = _run(session, _pipeline(session, tenant, places, "by_batches", stream, **settings))

    assert by_batches.status == by_records.status, (by_records.error_message, by_batches.error_message)
    assert _reason(by_batches) == _reason(by_records)
    if by_records.status != RunStatus.SUCCEEDED:
        return False, ways
    assert by_records.records_written == by_batches.records_written
    assert by_records.records_extracted == by_batches.records_extracted
    assert by_records.checkpoint_data == by_batches.checkpoint_data
    types = _column_types(places, made["by_records"], stream)
    assert types == _column_types(places, made["by_batches"], stream)
    names = [name for name, *_ in types if name != "_extracted_at"]
    assert _differing(places, stream, columns or names) == []
    return True, ways


def _with_nulls(values: pa.Array) -> pa.Array:
    return pa.concat_arrays([values, pa.nulls(1, values.type)])


@pytest.mark.parametrize("name", sorted(_TYPES))
def test_each_type_lands_as_the_record_path_lands_it(session, tenant, places, name):
    into, storage = places[0], places[3]  # noqa: F811
    values = _TYPES[name]
    _put(storage, "facts/part-0.parquet", pa.table({name: _with_nulls(values)}))
    landed, ways = _lands_the_same(session, tenant, places)
    outcomes = [landed]
    if not landed:
        # A value the destination refuses fails its whole run: each value then alone, so one
        # refusal doesn't stand in for the values beside it.
        for n in range(len(values)):
            _put(storage, f"one_{n}/part-0.parquet", pa.table({name: values.slice(n, 1)}))
            one, _ = _lands_the_same(session, tenant, places, stream=f"one_{n}")
            outcomes.append(one)

    if name in _ON_RECORDS or (into == "azuresql" and name in _ON_RECORDS_INTO_SQL_SERVER):
        assert ways <= {"records"}
    else:
        assert ways == {"batches"}
        assert any(outcomes)


def _every(into: str) -> dict:
    return {
        name: values
        for name, values in _TYPES.items()
        if "not_numbers" not in name
        and "past_python" not in name
        and not (into == "azuresql" and name in ("body_with_nul", "wide", *_ON_RECORDS_INTO_SQL_SERVER))
    }


def test_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(session, tenant, places, monkeypatch):
    # What every rule of the batch path comes to: rows an earlier version loaded by records are
    # the same rows to a run by batches, so it writes nothing. A file for each type, so that a
    # type with no text keeps only its own file on records.
    into, storage = places[0], places[3]  # noqa: F811
    monkeypatch.setattr(folder_source, "_SAMPLE_FILES", 100)
    rows = 0
    for name, values in _every(into).items():
        _put(storage, f"facts/{name}.parquet", pa.table({name: _with_nulls(values)}))
        rows += len(values) + 1
    pipeline = _pipeline(session, tenant, places, "by_batches")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    # A column of lists or of structs is jsonb, which has no text: such a folder stays on records.
    assert ways == {"records"}
    assert (first.records_written, again.records_written) == (rows, 0)


def test_rows_of_the_types_with_a_text_are_matched_when_loaded_again_by_batches(session, tenant, places, monkeypatch):
    into, storage = places[0], places[3]  # noqa: F811
    monkeypatch.setattr(folder_source, "_SAMPLE_FILES", 100)
    rows = 0
    for name, values in _every(into).items():
        if name in ("listed", "shaped"):
            continue
        _put(storage, f"facts/{name}.parquet", pa.table({name: _with_nulls(values)}))
        rows += len(values) + 1
    pipeline = _pipeline(session, tenant, places, "by_batches")
    first, ways = _run(session, pipeline, RecordsOnly)
    assert ways == {"records"} and first.status == RunStatus.SUCCEEDED, first.error_message
    again, ways = _run(session, pipeline)

    assert again.status == RunStatus.SUCCEEDED, again.error_message
    # The files with no text for a value (a time zone's offset, a span of time, U+0000) go as
    # records among the batches.
    assert ways == {"batches", "records"}
    assert (first.records_written, again.records_written) == (rows, 0)


def test_a_file_of_another_type_goes_as_records_among_the_batches(session, tenant, places):
    # The folder's column is the widest of its newest files': a narrower file's whole numbers
    # still go as text, a file whose column is another type's as the records it always was.
    storage = places[3]  # noqa: F811
    _put(
        storage,
        "facts/a.parquet",
        pa.table({"n": pa.array([1, 2], pa.int32()), "t": ["a", "b"]}),
        NOW - timedelta(hours=5),
    )
    _put(
        storage, "facts/b.parquet", pa.table({"n": pa.array([2**40], pa.int64()), "t": ["c"]}), NOW - timedelta(hours=4)
    )
    _put(
        storage,
        "facts/c.parquet",
        pa.table({"r": pa.array([0.5], pa.float32())}),
        NOW - timedelta(hours=3),
    )
    _put(storage, "facts/d.parquet", pa.table({"t": ["only t"]}), NOW - timedelta(hours=2))
    _put(
        storage,
        "facts/e.parquet",
        pa.table({"r": pa.array([5.5]), "t": pa.array([7], pa.int64())}),
        NOW - timedelta(hours=1),
    )

    landed, ways = _lands_the_same(session, tenant, places)

    assert landed
    assert ways == {"batches", "records"}


def test_files_of_whole_numbers_decimals_and_doubles_land_alike(session, tenant, places):
    # Their column is numeric with no precision, which SQL Server holds less of: accepted (_run), and
    # staged from records there, as every such column is.
    storage = places[3]  # noqa: F811
    decimals = pa.array([Decimal("7.25")], pa.decimal128(9, 2))
    for hours, n in ((3, pa.array([2**53 + 1], pa.int64())), (2, decimals), (1, pa.array([5.5, 0.1]))):
        _put(storage, f"facts/{hours}.parquet", pa.table({"n": n}), NOW - timedelta(hours=hours))
    landed, _ = _lands_the_same(session, tenant, places)
    assert landed


def test_a_column_the_folder_lacks_is_refused_as_a_record_read_refuses_it(session, tenant, places, monkeypatch):
    storage = places[3]  # noqa: F811
    monkeypatch.setattr(folder_source, "_SAMPLE_FILES", 1)
    _put(storage, "facts/old.parquet", pa.table({"n": [1], "gone": ["x"]}), NOW - timedelta(hours=2))
    _put(storage, "facts/new.parquet", pa.table({"n": [2]}), NOW - timedelta(hours=1))

    landed, _ = _lands_the_same(session, tenant, places)

    assert not landed


def test_a_value_past_the_folders_type_is_refused_as_a_record_read_refuses_it(session, tenant, places, monkeypatch):
    storage = places[3]  # noqa: F811
    monkeypatch.setattr(folder_source, "_SAMPLE_FILES", 1)
    _put(storage, "facts/old.parquet", pa.table({"n": pa.array([1, 2**40], pa.int64())}), NOW - timedelta(hours=2))
    _put(storage, "facts/new.parquet", pa.table({"n": pa.array([2], pa.int32())}), NOW - timedelta(hours=1))

    landed, _ = _lands_the_same(session, tenant, places)

    assert not landed


def test_only_the_copied_columns_are_read(session, tenant, places):
    made, storage = places[2], places[3]  # noqa: F811
    _put(storage, "facts/a.parquet", pa.table({"kept": ["a", "b"], "left_out": [[1], [2]]}))
    settings = {"read_config": {"columns": ["_file", "_file_row", "kept"]}}

    landed, ways = _lands_the_same(session, tenant, places, **settings)

    assert landed and ways == {"batches"}
    assert [name for name, *_ in _column_types(places, made["by_batches"], "facts")] == [
        "_extracted_at",
        "_file",
        "_file_row",
        "kept",
    ]


@pytest.mark.parametrize("write_mode", [WriteMode.MERGE, WriteMode.APPEND])
def test_an_incremental_read_saves_what_the_record_path_saves(session, tenant, places, write_mode):
    # Each part of a read that ends at files_per_run, and the read after a new file, by both ways:
    # the same rows, the same watermark and the same place to carry on from.
    storage = places[3]  # noqa: F811
    for i in range(5):
        _put(storage, f"facts/part-{i}.parquet", pa.table({"n": [i, i + 10]}), NOW - timedelta(hours=9 - i))
    settings = {
        "read_strategy": ReadStrategy.INCREMENTAL,
        "write_mode": write_mode,
        "read_config": {"cursor_column": "_file_modified_at"},
        "options": {"files_per_run": 2},
    }
    by_records = _pipeline(session, tenant, places, "by_records", **settings)
    by_batches = _pipeline(session, tenant, places, "by_batches", **settings)

    for part in range(4):
        if part == 3:
            _put(storage, "facts/part-9.parquet", pa.table({"n": [99]}), NOW - timedelta(minutes=30))
        one, ways = _run(session, by_records, RecordsOnly)
        assert one.status == RunStatus.SUCCEEDED and ways <= {"records"}, one.error_message
        other, ways = _run(session, by_batches)
        assert other.status == RunStatus.SUCCEEDED, other.error_message
        assert ways == ({"batches"} if one.records_extracted else set())
        assert (one.records_extracted, one.records_written) == (other.records_extracted, other.records_written)
        assert one.checkpoint_data == other.checkpoint_data
    assert one.records_extracted == 1
    assert _differing(places, "facts", ["n", "_file_modified_at"]) == []


def test_a_file_that_doesnt_fit_ends_a_part_before_it_by_batches_too(session, tenant, places, monkeypatch):
    # A read in parts stops before a file wider than the folder's columns, widens them and reads
    # it on the next run: the rows as text before it are staged, and the run after reads it.
    storage = places[3]  # noqa: F811
    monkeypatch.setattr(folder_source, "_SAMPLE_FILES", 1)
    _put(storage, "facts/a.parquet", pa.table({"n": pa.array([1], pa.int32())}), NOW - timedelta(hours=5))
    _put(storage, "facts/b.parquet", pa.table({"n": pa.array([2**40], pa.int64())}), NOW - timedelta(hours=4))
    _put(storage, "facts/c.parquet", pa.table({"n": pa.array([3], pa.int32())}), NOW - timedelta(hours=3))
    settings = {"read_strategy": ReadStrategy.INCREMENTAL, "read_config": {"cursor_column": "_file_modified_at"}}
    by_records = _pipeline(session, tenant, places, "by_records", **settings)
    by_batches = _pipeline(session, tenant, places, "by_batches", **settings)

    seen = []
    for _ in range(3):
        one, _ = _run(session, by_records, RecordsOnly)
        other, ways = _run(session, by_batches)
        assert one.status == other.status == RunStatus.SUCCEEDED, (one.error_message, other.error_message)
        assert (one.records_extracted, one.records_written) == (other.records_extracted, other.records_written)
        assert one.checkpoint_data == other.checkpoint_data
        seen.append((other.records_extracted, ways))
    assert seen[0] == (1, {"batches"})
    assert sum(count for count, _ in seen) >= 3
    assert _differing(places, "facts", ["n"]) == []


def test_other_files_than_parquet_stay_on_records(session, tenant, places):
    storage = places[3]  # noqa: F811
    storage.put("facts/a.csv", b"n,t\n1,a\n", NOW - timedelta(hours=1))
    pipeline = _pipeline(session, tenant, places, "by_batches", options={"file_format": "csv"})

    run, ways = _run(session, pipeline)

    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert ways == {"records"}


def _source() -> AzureBlobSource:
    source = AzureBlobSource(read_options={"file_format": "parquet"})
    source.connect({"account": "acct", "container": "data", "sas_token": SAS})
    return source


@pytest.mark.parametrize("most, counts", [(8 << 20, [12]), (1, [2, 1] * 4)])
def test_batches_are_string_columns_gathered_across_files_in_the_reads_order(
    storage,  # noqa: F811
    monkeypatch,
    most,
    counts,
):
    # Gathered by the size of their text, never by a count of rows: wide rows make small batches.
    monkeypatch.setattr(folder_source, "_BATCH_BYTES", most)
    monkeypatch.setattr(folder_source, "_PARQUET_BATCH_ROWS", 2)
    for i in range(4):
        _put(
            storage,
            f"facts/part-{i}.parquet",
            pa.table({"n": [i * 3, i * 3 + 1, i * 3 + 2]}),
            NOW - timedelta(hours=9 - i),
        )
    source = _source()
    columns = list(source.discover("facts").columns)
    assert source.hands_over("facts", columns)

    batches = list(source.extract_batches("facts", columns))

    assert all(isinstance(batch, Batch) and batch.text == "postgres" for batch in batches)
    assert {str(kind) for batch in batches for kind in batch.rows.schema.types} == {"string"}
    assert [batch.count for batch in batches] == counts
    table = pa.concat_tables([batch.rows for batch in batches])
    assert table.column_names == columns
    assert table.column("n").to_pylist() == [str(i) for i in range(12)]
    assert table.column("_file_row").to_pylist() == ["1", "2", "3"] * 4
    assert table.column("_file").to_pylist() == [f"facts/part-{i}.parquet" for i in range(4) for _ in range(3)]
    assert table.column("_file_modified_at").to_pylist()[0] == "2026-10-26 03:00:00+00"
    assert source.highest_cursor() == NOW - timedelta(hours=6)


def test_a_folder_with_a_column_that_has_no_text_is_not_handed_over(storage):  # noqa: F811
    _put(storage, "facts/a.parquet", pa.table({"n": [1], "listed": [[1]]}))
    source = _source()
    columns = list(source.discover("facts").columns)

    assert not source.hands_over("facts", columns)
    assert source.hands_over("facts", [c for c in columns if c != "listed"])


def test_a_decimal_is_written_whole_whatever_its_size():
    values = [Decimal("0E-10"), Decimal("-1.234E-7"), Decimal("12345678901234567890.0123456789"), None]
    column = pa.array(values, pa.decimal128(38, 10))

    assert _plain_decimal(column, 10).to_pylist() == [
        "0.0000000000",
        "-0.0000001234",
        "12345678901234567890.0123456789",
        None,
    ]
    assert _plain_decimal(column.slice(1, 2), 10).to_pylist() == ["-0.0000001234", "12345678901234567890.0123456789"]
    assert _plain_decimal(pa.array([Decimal("-5"), Decimal("0")], pa.decimal128(5, 0)), 0).to_pylist() == ["-5", "0"]


@pytest.mark.parametrize(
    "values, pg_type, text",
    [
        (pa.array([True, False, None]), "boolean", ["t", "f", None]),
        (pa.array([1.5, 1e22, 0.1]), "double precision", ["1.5", "1e+22", "0.1"]),
        (pa.array([0.1], pa.float32()), "real", ["0.10000000149011612"]),
        (
            pa.array([datetime(2024, 1, 2, 3, 4, 5, 120000), datetime(2024, 1, 2, 3, 4, 10)], _US),
            "timestamp without time zone",
            ["2024-01-02 03:04:05.12", "2024-01-02 03:04:10"],
        ),
        (
            pa.array([datetime(2024, 1, 2, 3, 4)], pa.timestamp("us", "UTC")),
            "timestamp with time zone",
            ["2024-01-02 03:04:00+00"],
        ),
        (
            pa.array([time(3, 4, 5, 500000), time(10, 0)], pa.time64("us")),
            "time without time zone",
            ["03:04:05.5", "10:00:00"],
        ),
        (pa.array([b"\x00\xff", b""]), "bytea", ["\\x00ff", "\\x"]),
        (pa.array([1, 2], pa.int32()), "bigint", ["1", "2"]),
    ],
)
def test_a_column_is_written_as_a_postgresql_server_writes_it(values, pg_type, text):
    assert _column_text(values, pg_type).to_pylist() == text


@pytest.mark.parametrize(
    "values, pg_type",
    [
        (pa.array([2**40], pa.int64()), "integer"),
        (pa.array(["a"]), "bigint"),
        (pa.array([1], pa.int64()), "text"),
        (pa.array([1.5]), "numeric"),
        (pa.array(["a\x00"]), "text"),
        (pa.array([datetime(2024, 1, 1)], pa.timestamp("us", "Europe/Paris")), "timestamp with time zone"),
        # A coarser unit past what microseconds hold would wrap into a time that fits.
        (pa.array([18446744073709552], pa.timestamp("ms")), "timestamp without time zone"),
        (pa.array([2**62], pa.timestamp("s", "UTC")), "timestamp with time zone"),
        (pa.array([Decimal("1E+3")], pa.decimal128(3, -3)), "numeric(3,-3)"),
    ],
)
def test_a_column_with_no_text_says_so(values, pg_type):
    assert _column_text(values, pg_type) is None


def test_a_files_time_is_written_only_in_utc():
    assert _instant_text(datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)) == "2026-01-02 03:04:05+00"
    assert _instant_text(datetime(2026, 1, 2, 3, 4, 5, 120000, tzinfo=timezone.utc)) == "2026-01-02 03:04:05.12+00"
    assert _instant_text(datetime(2026, 1, 2, tzinfo=timezone(timedelta(hours=2)))) is None
