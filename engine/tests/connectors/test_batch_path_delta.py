import uuid
from datetime import date, datetime, time, timezone
from decimal import Decimal

import psycopg2
import pyarrow as pa
import pyarrow.compute as pc
import pytest
from deltalake import DeltaTable

from ferryman.connectors.base import ChangeRead
from ferryman.connectors.delta_destination import _as_instant, _as_iso_time, _delta_type, _from_postgres, _value
from ferryman.connectors.destinations.azure_blob import AzureBlobDestination
from ferryman.connectors.folder_source import _column_text
from ferryman.connectors.sources.azure_blob import AzureBlobSource
from ferryman.connectors.sources.azure_sql import AzureSqlSource
from ferryman.connectors.sources.mysql import MySqlSource
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.enums import DeleteStrategy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Batch
from ferryman.worker.executor import _by_batches
from tests.connectors.test_azure_blob import SAS, storage  # noqa: F401 (a fixture)
from tests.connectors.test_batch_path import _CARRIED_AS_A_VALUE, _CARRIED_AS_TEXT, _TYPES, _make_types
from tests.connectors.test_batch_path_from_mysql import _ON_RECORDS as _MY_ON_RECORDS
from tests.connectors.test_batch_path_from_mysql import _TYPES as _MY_TYPES
from tests.connectors.test_batch_path_from_mysql import _ZEROS as _MY_ZEROS
from tests.connectors.test_batch_path_from_mysql import _make_table as _make_my_table
from tests.connectors.test_batch_path_from_mysql import _my, mysql_places  # noqa: F401 (a fixture)
from tests.connectors.test_batch_path_from_parquet import _ON_RECORDS as _PARQUET_ON_RECORDS
from tests.connectors.test_batch_path_from_parquet import _TYPES as _PARQUET_TYPES
from tests.connectors.test_batch_path_from_parquet import _put, _with_nulls
from tests.connectors.test_batch_path_from_sqlserver import _TYPES as _MS_TYPES
from tests.connectors.test_batch_path_from_sqlserver import _make_table as _make_ms_table
from tests.connectors.test_batch_path_from_sqlserver import places  # noqa: F401 (a fixture)

# A read from PostgreSQL reaches a Delta table two ways: as records, each value a Python object
# the destination types (delta_destination._value), and as batches of the server's own text,
# which it reads into its staging columns' Arrow types (_from_postgres). The record path is the
# measure, as in test_batch_path.py, whose types these are: each is loaded both ways into two
# tables, which must hold the same values in the same types, or both loads must be refused in the
# same words.

STAGING = "_dr_staging_batches"
# More values of the types Delta holds as their own, at the edges its readers have.
_MORE = {
    "scaled": ("numeric(10,2)", ["12.50", "-0.10", "7", "99999999.99"]),
    "too_many_digits": ("numeric(50,4)", ["1234567890123456789012345678901234.5678", "1e45", "1.5"]),
    "no_fraction": ("numeric(20,0)", ["18446744073709551615", "-1"]),
    "floats": ("real", ["0.1", "1e-45", "16777217", "'-Infinity'", "1.17549435e-38"]),
    "doubles_": ("double precision", ["'NaN'", "1e22", "1e-7", "123456789.125", "5e-324", "1.7976931348623157e308"]),
    "instants": (
        "timestamptz",
        [
            "'2024-02-29 12:00:00+00'",
            "'2024-02-29 12:00:00.5-03:30'",
            "'1883-11-18 12:00:00.123456+00'",
            "'9999-12-31 23:59:59.999999+00'",
            "'0044-03-15 12:00:00+00 BC'",
            "'infinity'",
        ],
    ),
    "moments_": ("timestamp", ["'2024-02-29 12:00:00'", "'2024-02-29 12:00:00.1'", "'0001-01-01 00:00:00'"]),
    "clocks": ("time", ["'12:34:56.1'", "'12:34:56.120000'", "'23:59:59.999999'", "'00:00:00'"]),
    "days_": ("date", ["'2024-02-29'", "'1970-01-01'", "'10000-01-01'"]),
    "truths_": ("boolean", ["true", "false"]),
    "many_bytes": ("bytea", ["'\\xDEADBEEF'", "'\\x'", "decode(repeat('ab', 70000), 'hex')"]),
}
_ALL = {**_TYPES, **_CARRIED_AS_TEXT, **_CARRIED_AS_A_VALUE, **_MORE}
# Held as a string that a record writes as Python renders it (a list as JSON, a time with its
# zone in ISO 8601), or a numeric the record path rounds to its decimal's scale: on records.
_ON_RECORDS = {
    "any_number",
    "zoned_clock",
    "numbers",
    "exact_numbers",
    "words",
    "moments",
    "zoned_clocks",
    "spans",
    "byte_lists",
    "docs",
    "days",
    "truths",
    "doubles",
    "padded_list",
    "names",
    "stamped",
    "counted",
}


@pytest.fixture
def source_config(pg_config):
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        _make_types(cur)
    conn.close()
    return pg_config


def _make(pg_config, table: str, columns: dict, zone: str | None = None) -> int:
    conn = psycopg2.connect(**pg_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        if zone is not None:
            cur.execute(f"SET TimeZone = '{zone}'")
        defs = ", ".join(f"{name} {kind}" for name, (kind, _) in columns.items())
        cur.execute(f"CREATE TABLE src.{table} (id integer PRIMARY KEY, {defs})")
        row = 0
        for name, (_, values) in columns.items():
            for value in values:
                row += 1
                cur.execute(f"INSERT INTO src.{table} (id, {name}) VALUES ({row}, {value})")
        cur.execute(f"INSERT INTO src.{table} (id) VALUES ({row + 1})")
    conn.close()
    return row + 1


def _dest(lake) -> AzureBlobDestination:
    dest = AzureBlobDestination()
    dest._account, dest._sas, dest._container = "acct", lake.sas, "data"
    dest._service = lake.storage
    return dest


def _load(lake, pg_config, table: str, folder: str, batches: bool, zone: str | None = None):
    # One load as the executor stages it: by batches where it would (_by_batches), else by records.
    source = PostgresSource()
    source.connect({**pg_config, "schema": "src", **({"options": f"-c TimeZone={zone}"} if zone else {})})
    dest = _dest(lake)
    way = "records"
    try:
        schema = source.discover(table)
        columns = dict(schema.columns)
        changes = dest.prepare_staging_table(STAGING, folder, schema, ["id"])
        if batches and _by_batches(source, dest, None, None, table, columns):
            way = "batches"
            for batch in source.extract_batches(table, list(columns)):
                assert isinstance(batch, Batch)
                dest.write_batch(STAGING, batch)
        else:
            dest.write_staging(STAGING, source.extract(table, None))
        result = dest.merge_to_final(
            STAGING, folder, ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE, refill=changes.refill
        )
        return way, result, None
    except PipelineConfigError as exc:
        return way, None, str(exc)
    finally:
        dest.close()
        source.close()


def _held(lake, folder: str):
    table = DeltaTable(lake.uri(folder), storage_options=lake.options).to_pyarrow_table()
    table = table.drop_columns(["_extracted_at"])
    table = table.take(pc.sort_indices(table, sort_keys=[("id", "ascending")]))
    # By what each value prints as: a NaN is itself, and 0.0 is not -0.0.
    return table.schema, repr(table.to_pylist())


def _lands_the_same(lake, pg_config, table: str, columns: dict, zone: str | None = None):
    rows = _make(pg_config, table, columns, zone)
    _, by_records, refused = _load(lake, pg_config, table, f"records/{table}", False, zone)
    way, by_batches, refused_too = _load(lake, pg_config, table, f"batches/{table}", True, zone)

    assert refused_too == refused
    if refused is not None:
        return False, way
    assert by_records.records_written == by_batches.records_written == rows
    assert _held(lake, f"batches/{table}") == _held(lake, f"records/{table}")
    return True, way


@pytest.mark.parametrize("name", sorted(_ALL))
def test_each_type_lands_as_the_record_path_lands_it(lake, source_config, name):
    kind, values = _ALL[name]
    landed, way = _lands_the_same(lake, source_config, "every", {name: (kind, values)})
    outcomes = [landed]
    if not landed:
        # A value the destination refuses fails its whole load: each value then alone, so one
        # refusal doesn't stand in for the values beside it.
        for n, value in enumerate(values):
            one, _ = _lands_the_same(lake, source_config, f"one_{n}", {name: (kind, [value])})
            outcomes.append(one)

    assert way == ("records" if name in _ON_RECORDS else "batches")
    assert any(outcomes)


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "America/St_Johns", "Europe/Amsterdam"])
def test_an_instant_lands_the_same_whatever_zone_the_source_writes_it_in(lake, source_config, zone):
    # Amsterdam's offset before 1937 has seconds, which the server writes and Arrow doesn't read.
    values = ["'2024-02-29 12:00:00.123456+00'", "'1900-01-01 00:00:00+00'", "'0001-01-01 00:00:00+00'"]
    landed, way = _lands_the_same(lake, source_config, "zoned", {"at": ("timestamptz", values)}, zone)

    assert landed and way == "batches"


def test_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(lake, source_config):
    # What every rule of the batch path comes to: rows an earlier version loaded by records are
    # the same rows to a load by batches, so it writes nothing.
    columns = {
        name: (kind, [v for v in values if "infinity" not in v.lower() and " BC" not in v and "10000-" not in v])
        for name, (kind, values) in _ALL.items()
        if name not in _ON_RECORDS | {"day", "moment", "too_many_digits"}
    }
    rows = _make(source_config, "things", columns)
    way, first, refused = _load(lake, source_config, "things", "things", False)
    assert (way, refused) == ("records", None)
    way, again, refused = _load(lake, source_config, "things", "things", True)

    assert (way, refused) == ("batches", None)
    assert (first.records_written, again.records_written) == (rows, 0)


def test_a_column_the_table_holds_wider_is_read_as_the_tables_type(lake, source_config):
    conn = psycopg2.connect(**source_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, n bigint, f double precision, d numeric(12,4))")
        cur.execute("INSERT INTO src.things VALUES (1, 9223372036854775807, 0.1, 12345678.1234)")
    conn.close()
    assert _load(lake, source_config, "things", "things", False)[2] is None
    conn = psycopg2.connect(**source_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("DROP TABLE src.things")
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, n integer, f real, d numeric(8,2))")
        cur.execute("INSERT INTO src.things VALUES (1, 9223372, 0.1, 123456.12), (2, 7, 1.5, 0.5)")
    conn.close()
    # The same narrower rows by records into a second table made wide the same way.
    way, _, refused = _load(lake, source_config, "things", "things", True)
    assert (way, refused) == ("batches", None)
    table = DeltaTable(lake.uri("things"), storage_options=lake.options).to_pyarrow_table()
    rows = {r["id"]: (r["n"], r["f"], str(r["d"])) for r in table.to_pylist()}

    assert table.schema.field("n").type == pa.int64() and table.schema.field("f").type == pa.float64()
    # A real read into a double column is the double a record carries, 0.1, not the float's.
    assert rows == {1: (9223372, 0.1, "123456.1200"), 2: (7, 1.5, "0.5000")}


def _text(values) -> pa.ChunkedArray:
    return pa.chunked_array([pa.array(values, pa.string())])


def test_an_instants_text_is_read_with_any_offset_the_server_writes():
    read = _as_instant(
        _text(
            [
                "2024-02-29 12:00:00+00",
                "2024-02-29 12:00:00.5+05:30",
                "2024-02-29 12:00:00.123456-08",
                "1900-01-01 00:19:32+00:19:32",
                None,
            ]
        )
    )
    assert read.type == pa.timestamp("us", "UTC")
    assert [None if v is None else v.isoformat() for v in read.to_pylist()] == [
        "2024-02-29T12:00:00+00:00",
        "2024-02-29T06:30:00.500000+00:00",
        "2024-02-29T20:00:00.123456+00:00",
        "1900-01-01T00:00:00+00:00",
        None,
    ]
    for outside in ("infinity", "2024-02-29 12:00:00", "0044-03-15 12:00:00+00 BC", "2024-02-29T12:00:00+00"):
        with pytest.raises(ValueError):
            _as_instant(_text([outside]))


def test_a_times_text_is_written_as_a_records_time_is():
    read = _as_iso_time(_text(["12:34:56.1", "12:34:56", "12:34:56.123456", "24:00:00", None]))
    assert read.to_pylist() == ["12:34:56.100000", "12:34:56", "12:34:56.123456", "24:00:00", None]


@pytest.mark.parametrize(
    "source_type, arrow, values",
    [
        ("integer", pa.int32(), ["0x10"]),
        ("integer", pa.int32(), [" 1"]),
        ("integer", pa.int32(), ["2147483648"]),
        ("numeric(10,2)", pa.decimal128(10, 2), ["1e2"]),
        ("numeric(10,2)", pa.decimal128(10, 2), ["NaN"]),
        ("numeric(10,2)", pa.decimal128(10, 2), ["123456789.00"]),
        ("double precision", pa.float64(), ["0x1p3"]),
        ("boolean", pa.bool_(), ["true"]),
        ("date", pa.date32(), ["infinity"]),
        ("date", pa.date32(), ["2024-02-30"]),
        ("timestamp without time zone", pa.timestamp("us"), ["2024-02-29T12:00:00"]),
        ("bytea", pa.binary(), ["\\x0"]),
        ("bytea", pa.binary(), ["00ff"]),
    ],
)
def test_a_value_outside_its_types_one_form_is_refused_never_read_more_loosely(source_type, arrow, values):
    read = _from_postgres(source_type, arrow)
    assert read is not None
    with pytest.raises((ValueError, pa.ArrowException)):
        read(_text(values))


@pytest.mark.parametrize(
    "source_type, arrow",
    [
        ("numeric", pa.decimal128(38, 18)),
        ("numeric(50,20)", pa.decimal128(38, 18)),
        ("integer[]", pa.string()),
        ("time with time zone", pa.string()),
        ("integer", pa.string()),
        ("text", pa.int32()),
        ("timestamp with time zone", pa.timestamp("us")),
    ],
)
def test_a_type_with_no_reading_that_lands_a_records_value_has_none(source_type, arrow):
    assert _from_postgres(source_type, arrow) is None


def test_a_value_that_doesnt_fit_names_its_column_never_the_value(lake, source_config):
    conn = psycopg2.connect(**source_config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("CREATE TABLE src.things (id integer PRIMARY KEY, at date)")
        cur.execute("INSERT INTO src.things VALUES (1, '2024-01-01'), (2, 'infinity')")
    conn.close()
    way, _, refused = _load(lake, source_config, "things", "things", True)

    assert way == "batches"
    assert refused == "A value of column at doesn't fit the destination column's type, date."


@pytest.mark.parametrize(
    "values, pg_type",
    [
        (pa.array([1, -(2**31), None], pa.int32()), "integer"),
        (pa.array([2**64 - 1, 0], pa.uint64()), "numeric(20,0)"),
        (pa.array([Decimal("1.50"), Decimal("-0.01"), None], pa.decimal128(10, 2)), "numeric(10,2)"),
        (
            pa.array([0.1, float("nan"), float("inf"), float("-inf"), -0.0, 1e22, 1e-7], pa.float64()),
            "double precision",
        ),
        (pa.array([0.1, 16777216.0, float("nan")], pa.float32()), "real"),
        (pa.array([True, False, None], pa.bool_()), "boolean"),
        (pa.array([date(2024, 2, 29), date(1, 1, 1)], pa.date32()), "date"),
        (pa.array([datetime(2024, 2, 29, 12, 0, 0, 100000)], pa.timestamp("us")), "timestamp without time zone"),
        (
            pa.array([datetime(2024, 2, 29, 12, 0, 0, 5, tzinfo=timezone.utc)], pa.timestamp("us", "UTC")),
            "timestamp with time zone",
        ),
        (pa.array([time(12, 34, 56, 100000), time(1, 2, 3)], pa.time64("us")), "time without time zone"),
        (pa.array([b"\x00\xff", b"", None], pa.binary()), "bytea"),
        (pa.array(["a", "", None], pa.string()), "text"),
    ],
)
def test_a_parquet_files_text_is_read_as_its_record_is_typed(values, pg_type):
    # A folder's Parquet files hand over text in PostgreSQL's forms (FolderSource): read here,
    # it is what _value makes of the Python values the record path takes from the same column.
    kind = _delta_type(pg_type)
    text = _column_text(values, pg_type)
    assert text is not None
    read = _from_postgres(pg_type, kind)
    landed = (read(text) if read is not None else text).cast(kind)
    as_records = pa.array([_value(v, kind) for v in values.to_pylist()], kind)

    assert repr(landed.to_pylist()) == repr(as_records.to_pylist())


# A folder's Parquet files into a Delta table, whole: the source's own batches (its records among
# them) against its records, type by type, as test_batch_path_from_parquet.py loads them into the
# databases.
_FILE_KEY = ["_file", "_file_row"]


def _load_folder(lake, folder: str, into: str, batches: bool):
    source = AzureBlobSource(read_options={"file_format": "parquet"})
    source.connect({"account": "acct", "container": "data", "sas_token": SAS})
    dest = _dest(lake)
    ways = set()
    try:
        schema = source.discover(folder)
        columns = dict(schema.columns)
        changes = dest.prepare_staging_table(STAGING, into, schema, _FILE_KEY)
        if batches and _by_batches(source, dest, None, None, folder, columns):
            for rows in source.extract_batches(folder, list(columns)):
                if isinstance(rows, Batch):
                    ways.add("batches")
                    dest.write_batch(STAGING, rows)
                else:
                    ways.add("records")
                    dest.write_staging(STAGING, rows)
        else:
            ways.add("records")
            dest.write_staging(STAGING, source.extract(folder, None))
        result = dest.merge_to_final(
            STAGING, into, _FILE_KEY, WriteMode.MERGE, DeleteStrategy.IGNORE, refill=changes.refill
        )
        return ways, result, None
    except PipelineConfigError as exc:
        return ways, None, str(exc)
    except OverflowError as exc:
        # A year Python has no date for fails a read by records, and the rows that go as records.
        return ways, None, f"{type(exc).__name__}: {exc}"
    finally:
        dest.close()
        source.close()


def _held_of_files(lake, folder: str):
    table = DeltaTable(lake.uri(folder), storage_options=lake.options).to_pyarrow_table()
    table = table.drop_columns(["_extracted_at"])
    table = table.take(pc.sort_indices(table, sort_keys=[(c, "ascending") for c in _FILE_KEY]))
    return table.schema, repr(table.to_pylist())


def _files_land_the_same(lake, folder: str):
    _, by_records, refused = _load_folder(lake, folder, f"records/{folder}", False)
    ways, by_batches, refused_too = _load_folder(lake, folder, f"batches/{folder}", True)

    assert refused_too == refused
    if refused is not None:
        return False, ways
    assert by_records.records_written == by_batches.records_written
    assert _held_of_files(lake, f"batches/{folder}") == _held_of_files(lake, f"records/{folder}")
    return True, ways


@pytest.mark.parametrize("name", sorted(_PARQUET_TYPES))
def test_each_type_of_a_parquet_file_lands_as_the_record_path_lands_it(lake, storage, name):  # noqa: F811
    values = _PARQUET_TYPES[name]
    _put(storage, f"{name}/part-0.parquet", pa.table({name: _with_nulls(values)}))
    landed, ways = _files_land_the_same(lake, name)
    outcomes = [landed]
    if not landed:
        for n in range(len(values)):
            _put(storage, f"{name}_{n}/part-0.parquet", pa.table({name: values.slice(n, 1)}))
            outcomes.append(_files_land_the_same(lake, f"{name}_{n}")[0])

    if "batches" in ways:
        assert any(outcomes)


def test_parquet_files_loaded_by_records_are_matched_when_loaded_again_by_batches(lake, storage):  # noqa: F811
    names = [
        n for n in sorted(_PARQUET_TYPES) if "not_numbers" not in n and n != "wide" and n not in _PARQUET_ON_RECORDS
    ]
    size = max(len(_PARQUET_TYPES[n]) for n in names) + 1
    table = pa.table(
        {
            n: pa.concat_arrays([_PARQUET_TYPES[n], pa.nulls(size - len(_PARQUET_TYPES[n]), _PARQUET_TYPES[n].type)])
            for n in names
        }
    )
    _put(storage, "every/part-0.parquet", table)
    _, first, refused = _load_folder(lake, "every", "again/every", False)
    assert refused is None and first.records_written == size

    ways, again, refused = _load_folder(lake, "every", "again/every", True)

    assert refused is None
    assert (again.records_inserted, again.records_updated) == (0, 0)
    assert "batches" in ways


# A SQL Server table into a Delta table: the server's own text of each value (AzureSqlSource)
# read into the staging columns' types (_from_sqlserver), against its records, with the types and
# values test_batch_path_from_sqlserver.py loads into the databases.
def _load_table(lake, held, table: str, into: str, batches: bool):
    if isinstance(held[2].get("mysql"), dict):
        source = MySqlSource()
        source.connect(held[2]["mysql"])
    else:
        source = AzureSqlSource()
        source.connect({**held[1], "schema": held[2]["src"], "page_size": 3})
    dest = _dest(lake)
    way = "records"
    try:
        schema = source.discover(table)
        columns = dict(schema.columns)
        changes = dest.prepare_staging_table(STAGING, into, schema, ["id"])
        if batches and _by_batches(source, dest, None, None, table, columns):
            way = "batches"
            for batch in source.extract_batches(table, list(columns)):
                assert isinstance(batch, Batch)
                dest.write_batch(STAGING, batch)
        else:
            dest.write_staging(STAGING, source.extract(table, None))
        result = dest.merge_to_final(
            STAGING, into, ["id"], WriteMode.MERGE, DeleteStrategy.IGNORE, refill=changes.refill
        )
        return way, result, None
    except PipelineConfigError as exc:
        return way, None, str(exc)
    finally:
        dest.close()
        source.close()


def _tables_land_the_same(lake, held, table: str, columns: dict, make=None, mode=None):
    rows = _make_ms_table(held, table, columns) if make is None else make(held, table, columns, mode)
    _, by_records, refused = _load_table(lake, held, table, f"records/{table}", False)
    way, by_batches, refused_too = _load_table(lake, held, table, f"batches/{table}", True)

    assert refused_too == refused
    if refused is not None:
        return False, way
    assert by_records.records_written == by_batches.records_written == rows
    assert _held(lake, f"batches/{table}") == _held(lake, f"records/{table}")
    return True, way


# Held as a string that a record writes otherwise than the server's text of it.
_MS_ON_RECORDS: set[str] = set()


@pytest.mark.parametrize("name", sorted(_MS_TYPES))
def test_each_sql_server_type_lands_as_the_record_path_lands_it(lake, places, name):  # noqa: F811
    kind, values = _MS_TYPES[name]
    landed, way = _tables_land_the_same(lake, places, "every", {name: (kind, values)})
    outcomes = [landed]
    if not landed:
        for n, value in enumerate(values):
            outcomes.append(_tables_land_the_same(lake, places, f"one_{n}", {name: (kind, [value])})[0])

    if name in _MS_ON_RECORDS:
        assert way == "records"
    else:
        assert way == "batches"
        assert any(outcomes)


def test_sql_server_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(lake, places):  # noqa: F811
    columns = {name: kind for name, kind in _MS_TYPES.items() if name not in _MS_ON_RECORDS}
    rows = _make_ms_table(places, "things", columns)
    _, first, refused = _load_table(lake, places, "things", "again/things", False)
    assert refused is None and first.records_written == rows

    way, again, refused = _load_table(lake, places, "things", "again/things", True)

    assert refused is None and way == "batches"
    assert (again.records_inserted, again.records_updated) == (0, 0)


# A MySQL table into a Delta table, the same way (_from_mysql), with the types and values
# test_batch_path_from_mysql.py loads into the databases.
_MY_ALL = {
    **_MY_TYPES,
    # A time written with every digit its column keeps, as a time of day and as a span past one.
    "clock_digits": ("time(6)", ["'00:00:00'", "'12:00:00.1'", "'12:00:00.000001'", "'23:59:59.999999'"]),
    "clock_three": ("time(3)", ["'00:00:00'", "'12:00:00.1'", "'12:00:00.120'"]),
    "span_three": ("time(3)", ["'24:00:00'", "'-00:00:01.5'", "'-838:00:00.120'", "'100:00:00.001'"]),
    "span_digits": ("time(6)", ["'24:00:00'", "'-00:00:01.5'", "'838:59:59.000000'", "'-838:59:59'"]),
}


@pytest.mark.parametrize("name", sorted(_MY_ALL))
def test_each_mysql_type_lands_as_the_record_path_lands_it(lake, mysql_places, name):  # noqa: F811
    kind, values = _MY_ALL[name]
    landed, way = _tables_land_the_same(lake, mysql_places, f"every_{name}", {name: (kind, values)}, _make_my_table)
    outcomes = [landed]
    if not landed:
        for n, value in enumerate(values):
            one = _tables_land_the_same(lake, mysql_places, f"one_{name}_{n}", {name: (kind, [value])}, _make_my_table)
            outcomes.append(one[0])

    if name in _MY_ON_RECORDS | _MY_ON_RECORDS_INTO_DELTA:
        assert way == "records"
    else:
        assert way == "batches"
        assert any(outcomes)


_MY_ON_RECORDS_INTO_DELTA: set[str] = set()


@pytest.mark.parametrize("name", sorted(_MY_ZEROS))
def test_a_mysql_date_no_calendar_has_ends_as_its_record_ends(lake, mysql_places, name):  # noqa: F811
    kind, values = _MY_ZEROS[name]
    for n, value in enumerate(values):
        _tables_land_the_same(lake, mysql_places, f"zero_{name}_{n}", {name: (kind, [value])}, _make_my_table, "")


def test_mysql_rows_loaded_by_records_are_matched_when_loaded_again_by_batches(lake, mysql_places):  # noqa: F811
    columns = {name: kind for name, kind in _MY_ALL.items() if name not in _MY_ON_RECORDS}
    rows = _make_my_table(mysql_places, "things", columns)
    _, first, refused = _load_table(lake, mysql_places, "things", "again/things", False)
    assert refused is None and first.records_written == rows

    way, again, refused = _load_table(lake, mysql_places, "things", "again/things", True)

    assert refused is None and way == "batches"
    assert (again.records_inserted, again.records_updated) == (0, 0)


# A change read's first run into a Delta table: the snapshot's batches, with no operation on
# their rows, are to a change batch's merge what its records are.
def _follow_table(lake, held, table: str, into: str, batches: bool):
    source = MySqlSource()
    source.connect(held[2]["mysql"])
    dest = _dest(lake)
    read = ChangeRead(slot=f"dr_slot_{uuid.uuid4().hex}", key_columns=["id"])
    way = "records"
    try:
        schema = source.discover(table)
        columns = dict(schema.columns)
        changes = dest.prepare_staging_table(STAGING, into, schema, ["id"])
        if batches and _by_batches(source, dest, read, None, table, columns):
            way = "batches"
            for batch in source.extract_snapshot(table, list(columns), read):
                assert isinstance(batch, Batch)
                dest.write_batch(STAGING, batch)
        else:
            dest.write_staging(STAGING, source.extract(table, read))
        assert source.extracted_full_snapshot()
        return way, dest.apply_changes(
            STAGING, into, ["id"], DeleteStrategy.HARD_DELETE, full_snapshot=True, refill=changes.refill
        )
    finally:
        dest.close()
        source.close()


def test_a_change_reads_snapshot_lands_by_batches_as_by_records(lake, mysql_places):  # noqa: F811
    columns = {name: kind for name, kind in _MY_ALL.items() if name not in _MY_ON_RECORDS}
    rows = _make_my_table(mysql_places, "things", columns)
    _, by_records = _follow_table(lake, mysql_places, "things", "follow_records/things", False)
    way, by_batches = _follow_table(lake, mysql_places, "things", "follow_batches/things", True)

    assert way == "batches"
    assert by_records.records_inserted == by_batches.records_inserted == rows
    assert _held(lake, "follow_batches/things") == _held(lake, "follow_records/things")

    # The same rows again, less one the source no longer has: nothing written, one row removed.
    _my(mysql_places[2]["mysql"], ("DELETE FROM `things` WHERE id = 2",))
    way, again = _follow_table(lake, mysql_places, "things", "follow_records/things", True)
    assert way == "batches"
    assert (again.records_inserted, again.records_updated, again.records_deleted) == (0, 0, 1)
