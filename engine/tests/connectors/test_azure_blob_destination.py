import os
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest
from deltalake import DeltaTable, write_deltalake

from ferryman.alerts import headline
from ferryman.connectors.base import JsonText, SourceSchema
from ferryman.connectors.delta_destination import _delta_type, _is_widening, _kept_name, _value, _writing
from ferryman.connectors.destinations import azure_blob
from ferryman.connectors.destinations.azure_blob import AzureBlobDestination
from ferryman.enums import DeleteStrategy, Operation, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.records import Record
from tests.made import claimed_run, made_with


@pytest.fixture(autouse=True)
def _soft_deleting(monkeypatch):
    # These tests were written against tables that have _deleted_at, which a destination now adds
    # only for a pipeline that soft-deletes (#450): every instance here writes it, unless a test
    # sets curated_columns itself. The rule per strategy is in test_destination_contract.py.
    made_with(monkeypatch, AzureBlobDestination, curated_columns=frozenset({"_deleted_at"}))


STAGING = "_dr_staging_testpipeline"
PK = ["id"]
SCHEMA = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
REBUILD = TypeChangePolicy.REBUILD
NOW = datetime(2026, 10, 28, tzinfo=timezone.utc)


# Unit: types, widening, values, names -----------------------------------------------------------


@pytest.mark.parametrize(
    "pg, arrow",
    [
        ("smallint", pa.int16()),
        ("integer", pa.int32()),
        ("bigint", pa.int64()),
        ("numeric(10,2)", pa.decimal128(10, 2)),
        ("numeric", pa.decimal128(38, 18)),
        ("numeric(50,4)", pa.decimal128(38, 4)),
        ("real", pa.float32()),
        ("double precision", pa.float64()),
        ("boolean", pa.bool_()),
        ("date", pa.date32()),
        ("timestamp with time zone", pa.timestamp("us", "UTC")),
        ("timestamp(3) with time zone", pa.timestamp("us", "UTC")),
        ("timestamp without time zone", pa.timestamp("us")),
        ("bytea", pa.binary()),
        ("text", pa.string()),
        ("character varying(20)", pa.string()),
        ("uuid", pa.string()),
        ("time without time zone", pa.string()),
        ("interval", pa.string()),
        ("jsonb", pa.string()),
        ("integer[]", pa.string()),
    ],
)
def test_each_source_type_has_a_delta_type(pg, arrow):
    assert _delta_type(pg) == arrow


@pytest.mark.parametrize(
    "current, target, wider",
    [
        (pa.int16(), pa.int32(), True),
        (pa.int32(), pa.int64(), True),
        (pa.int64(), pa.int32(), False),
        (pa.int32(), pa.decimal128(12, 2), True),
        (pa.int32(), pa.decimal128(10, 2), False),
        (pa.decimal128(10, 2), pa.decimal128(12, 3), True),
        (pa.decimal128(10, 2), pa.decimal128(12, 1), False),
        (pa.float32(), pa.float64(), True),
        (pa.float64(), pa.float32(), False),
        (pa.int32(), pa.string(), False),
        (pa.date32(), pa.timestamp("us"), False),
    ],
)
def test_widening_follows_the_postgres_rules(current, target, wider):
    assert _is_widening(current, target) is wider


def test_values_take_the_form_their_column_holds():
    assert _value(Decimal("1.1234567890123456789012"), pa.decimal128(38, 18)) == Decimal("1.123456789012345679")
    # 20 digits before the point and 18 after are 38, past Python's default 28.
    assert _value(Decimal("12345678901234567890.5"), pa.decimal128(38, 18)) == Decimal("12345678901234567890.5")
    # Half away from zero, as Postgres and SQL Server round.
    assert _value(Decimal("-2.5"), pa.decimal128(5, 0)) == Decimal("-3")
    assert _value(0.1, pa.decimal128(5, 2)) == Decimal("0.10")
    assert _value(JsonText('{"n": 1.10}'), pa.string()) == '{"n": 1.10}'
    assert _value(["a", 1], pa.string()) == '["a", 1]'
    assert _value(time(3, 4, 5), pa.string()) == "03:04:05"
    assert _value(memoryview(b"\x00\xff"), pa.binary()) == b"\x00\xff"
    assert _value(None, pa.int32()) is None


def test_kept_names_never_collide():
    day = date(2026, 10, 28)
    assert _kept_name("v", set(), day) == "v_before_20261028"
    assert _kept_name("v", {"v_before_20261028"}, day) == "v_before_20261028_2"


@pytest.mark.parametrize("folder", ["orders", "sales/orders", "a.b/c-d_e", "2026/05"])
def test_a_folder_of_plain_segments_is_a_table(folder):
    assert AzureBlobDestination._folder(folder) == folder


@pytest.mark.parametrize("folder", ["_orders", "sales/_delta_log", ".hidden", "a//b", "my table", "a/../b", "é"])
def test_a_folder_that_would_be_hidden_or_need_encoding_is_refused(folder):
    with pytest.raises(PipelineConfigError, match="can't be a Delta table's folder"):
        AzureBlobDestination._folder(folder)


def test_it_is_registered_as_a_destination():
    from ferryman.connectors.registry import get_registry

    assert isinstance(get_registry().get_destination("azureblob"), AzureBlobDestination)


def test_connect_checks_the_host_as_a_destination_and_signs_in_now(mocker):
    from ferryman.connectors.endpoints import Endpoint

    check = mocker.patch.object(azure_blob, "check_endpoint", return_value=Endpoint("192.0.2.10", False))
    service = mocker.patch.object(azure_blob, "_BlobService")
    dest = AzureBlobDestination()
    dest.connect({"account": "acct", "container": "lake", "sas_token": "https://x/?sv=1&sig=abc"})
    check.assert_called_once_with("acct.blob.core.windows.net", 443, destination=True, https=True)
    service.assert_called_once_with("acct", "192.0.2.10", sas="sv=1&sig=abc", token=None, renew=None)
    service.return_value.probe.assert_called_once_with("lake")


def test_the_delta_writer_refuses_an_account_key_in_the_environment(monkeypatch):
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT_KEY", "k")
    dest = AzureBlobDestination()
    dest._account, dest._sas, dest._container = "acct", "sv=1&sig=abc", "lake"
    with pytest.raises(PipelineConfigError, match="Delta writer would sign in with"):
        dest._location("orders")


def test_delta_errors_become_a_run_outcome_without_the_sas():
    from deltalake.exceptions import CommitFailedError, DeltaError

    with pytest.raises(RuntimeError, match="committed first"):
        with _writing("orders", "Azure Storage"):
            raise CommitFailedError("a concurrent transaction")
    with pytest.raises(PipelineConfigError, match="Couldn't write the Delta table orders"):
        with _writing("orders", "Azure Storage"):
            raise DeltaError("bad schema")
    with pytest.raises(ConnectionError) as caught:
        with _writing("orders", "Azure Storage"):
            raise OSError("failed https://acct.blob.core.windows.net/x?sv=1&sig=secret")
    assert "sig=secret" not in str(caught.value)


def test_a_delta_error_never_carries_the_rows_it_previews():
    # delta-rs previews the rows that failed a table's checks, values and all (#172): the reason
    # is stored on the run and its first line goes out in alerts.
    from deltalake.exceptions import DeltaError

    with pytest.raises(PipelineConfigError) as caught:
        with _writing("orders", "Azure Storage"):
            raise DeltaError(
                "Generic DeltaTable error: External error: Invalid data found: 1 rows failed validation check.\n"
                "Preview of invalid data:\n\n+----+--------+\n| id | name   |\n+----+--------+\n|    | SECRET |\n+----+--------+"
            )
    assert "SECRET" not in str(caught.value) and "| id |" not in str(caught.value)
    assert str(caught.value).endswith(
        "A row breaks a NOT NULL column or a constraint of the table; its values aren't shown."
    )


def test_an_error_inside_batches_delta_rs_consumes_is_raised_as_itself(tmp_path):
    from ferryman.connectors.delta_destination import _Feed

    schema = pa.schema([pa.field("id", pa.int32())])

    def batches():
        yield pa.RecordBatch.from_arrays([pa.array([1], pa.int32())], schema=schema)
        raise PipelineConfigError("column id doesn't convert")

    feed = _Feed(schema, batches())
    with pytest.raises(PipelineConfigError, match="column id doesn't convert"):
        with feed.raising():
            write_deltalake(str(tmp_path / "t"), feed.reader)


# Integration: Azurite ---------------------------------------------------------------------------


def _dest(lake):
    dest = AzureBlobDestination()
    dest._account, dest._sas, dest._container = "acct", lake.sas, "data"
    dest._service = lake.storage
    return dest


def _rec(data, operation=None):
    return Record(stream="users", data=data, extracted_at=datetime.now(timezone.utc), operation=operation)


def _load(
    lake,
    records,
    schema=SCHEMA,
    write_mode=WriteMode.MERGE,
    delete=DeleteStrategy.IGNORE,
    policy=TypeChangePolicy.STOP,
    pk=PK,
    table="users",
):
    dest = _dest(lake)
    try:
        changes = dest.prepare_staging_table(STAGING, table, schema, pk, type_change=policy)
        dest.write_staging(STAGING, iter(records))
        result = dest.merge_to_final(STAGING, table, pk, write_mode, delete, refill=changes.refill)
    finally:
        dest.close()
    return result, changes


def _table(lake, folder="users"):
    return DeltaTable(lake.uri(folder), storage_options=lake.options)


def _rows(lake, folder="users", columns=("id", "name")):
    rows = _table(lake, folder).to_pyarrow_table().to_pylist()
    return sorted(tuple(r[c] for c in columns) for r in rows)


def _field(lake, column, folder="users"):
    return pa.schema(_table(lake, folder).schema().to_arrow()).field(column)


def _mark(lake, column, folder="users"):
    return (_field(lake, column, folder).metadata or {}).get(b"dataroute", b"").decode()


def test_merge_inserts_updates_and_keeps_the_newest_row_of_a_batch(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result, _ = _load(
        lake,
        [
            _rec({"id": 2, "name": "Bob"}),
            _rec({"id": 3, "name": "Cy"}),
            _rec({"id": 3, "name": "Cyd"}),
        ],
    )
    assert _rows(lake) == [(1, "Ada"), (2, "Bob"), (3, "Cyd")]
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 1, 1)
    # One commit to create the table, and one per run's write.
    assert _table(lake).version() == 2


def test_the_table_is_created_with_its_key_not_null_and_the_curated_columns(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    schema = pa.schema(_table(lake).schema().to_arrow())
    assert schema.names == ["id", "name", "_extracted_at", "_deleted_at"]
    assert (schema.field("id").nullable, schema.field("name").nullable, schema.field("_extracted_at").nullable) == (
        False,
        True,
        False,
    )
    assert schema.field("_extracted_at").type == pa.timestamp("us", "UTC")


def test_append_never_rewrites_a_row(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})], write_mode=WriteMode.APPEND)
    result, _ = _load(lake, [_rec({"id": 1, "name": "X"}), _rec({"id": 2, "name": "Bo"})], write_mode=WriteMode.APPEND)
    assert _rows(lake) == [(1, "Ada"), (2, "Bo")]
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 0, 1)


def _stamp(lake, rid=1):
    return dict(_rows(lake, columns=("id", "_extracted_at")))[rid]


def test_merge_writes_nothing_for_a_row_read_again_unchanged(lake):
    # A run reads at its watermark again, so its last row comes back every time: it was
    # rewritten, and committed, whether or not anything in it had changed.
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    version, first = _table(lake).version(), _stamp(lake)
    result, _ = _load(lake, [_rec({"id": 1, "name": "Ada"})])
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (0, 0, 1)
    assert _table(lake).version() == version and _stamp(lake) == first
    result, _ = _load(
        lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bob"}), _rec({"id": 3, "name": "Cy"})]
    )
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 1, 1)
    assert _table(lake).version() == version + 1
    assert _stamp(lake) == first and _stamp(lake, 2) > first


@pytest.mark.parametrize("first, second, changed", [("Ada", None, True), (None, "Ada", True), (None, None, False)])
def test_merge_tells_a_changed_value_from_the_same_one(lake, first, second, changed):
    _load(lake, [_rec({"id": 1, "name": first})])
    result, _ = _load(lake, [_rec({"id": 1, "name": second})])
    assert result.records_updated == int(changed)
    assert _rows(lake) == [(1, second)]


def test_a_row_of_every_kind_of_column_read_again_is_not_rewritten(lake):
    schema = SourceSchema(
        stream="users",
        columns={
            "id": "integer",
            "n": "numeric(12,4)",
            "f": "double precision",
            "t": "text",
            "b": "boolean",
            "d": "date",
            "ts": "timestamp with time zone",
            "nts": "timestamp without time zone",
            "u": "uuid",
            "raw": "bytea",
            "j": "jsonb",
            "a": "integer[]",
            "big": "bigint",
        },
    )
    row = {
        "id": 1,
        "n": Decimal("12.5000"),
        "f": 0.1,
        "t": "héllo",
        "b": True,
        "d": date(2026, 1, 2),
        "ts": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        "nts": datetime(2026, 1, 2, 3, 4, 5),
        "u": "6f1b6b0e-1c1f-4c0e-9f43-0a4b9a8d7c11",
        "raw": b"\x00\xff",
        "j": JsonText('{"a": 1}'),
        "a": "{1,2,3}",
        "big": 2**40,
    }
    _load(lake, [_rec(row)], schema=schema)
    version = _table(lake).version()
    result, _ = _load(lake, [_rec(row)], schema=schema)
    assert (result.records_inserted, result.records_updated) == (0, 0)
    assert _table(lake).version() == version
    for column, value in [
        ("n", Decimal("12.5001")),
        ("f", 0.2),
        ("b", False),
        ("d", date(2026, 1, 3)),
        ("raw", b"\x00\xfe"),
        ("ts", datetime(2026, 1, 2, 3, 4, 6, tzinfo=timezone.utc)),
        ("nts", datetime(2026, 1, 2, 3, 4, 6)),
        ("j", JsonText('{"a": 2}')),
        ("big", 2**40 + 1),
    ]:
        row = {**row, column: value}
        result, _ = _load(lake, [_rec(row)], schema=schema)
        assert result.records_updated == 1, column


def test_a_row_marked_deleted_that_comes_back_unchanged_is_live_again(lake):
    soft = DeleteStrategy.SOFT_DELETE
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})], delete=soft)
    _load(lake, [_rec({"id": 1, "name": "Ada"})], delete=soft)
    result, _ = _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})], delete=soft)
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (0, 1, 0)
    assert [d for _, d in _rows(lake, columns=("id", "_deleted_at"))] == [None, None]


def test_replace_overwrites_and_counts_what_it_removed(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result, _ = _load(
        lake, [_rec({"id": 3, "name": "Cy"}), _rec({"id": 3, "name": "Cyd"})], write_mode=WriteMode.REPLACE
    )
    assert _rows(lake) == [(3, "Cyd")]
    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (1, 2, 1)
    assert _field(lake, "id").nullable is False


def test_hard_delete_removes_and_soft_delete_marks_absent_keys(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result, _ = _load(lake, [_rec({"id": 1, "name": "Ada"})], delete=DeleteStrategy.SOFT_DELETE)
    assert (result.records_updated, result.records_deleted) == (0, 1)
    assert _rows(lake, columns=("id", "_deleted_at"))[0][1] is None
    assert _rows(lake, columns=("id", "_deleted_at"))[1][1] is not None
    # Marked once: a second run leaves it, and its time, alone.
    marked = _rows(lake, columns=("id", "_deleted_at"))[1][1]
    result, _ = _load(lake, [_rec({"id": 1, "name": "Ada"})], delete=DeleteStrategy.SOFT_DELETE)
    assert result.records_deleted == 0
    assert _rows(lake, columns=("id", "_deleted_at"))[1][1] == marked
    # Back in the snapshot, it is live again.
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})], delete=DeleteStrategy.SOFT_DELETE)
    assert [d for _, d in _rows(lake, columns=("id", "_deleted_at"))] == [None, None]
    result, _ = _load(lake, [_rec({"id": 2, "name": "Bo"})], delete=DeleteStrategy.HARD_DELETE)
    assert _rows(lake) == [(2, "Bo")]
    assert result.records_deleted == 1


@pytest.mark.parametrize(
    "delete, given",
    [(DeleteStrategy.IGNORE, 2), (DeleteStrategy.HARD_DELETE, 3), (DeleteStrategy.SOFT_DELETE, 3)],
)
def test_a_merge_is_given_only_the_rows_it_writes(lake, mocker, delete, given):
    # delta-rs (1.6 and later) holds each matched row no clause writes as a record batch of its
    # own until the merge ends: a full load of 1,010,000 rows of which 20,000 were new or changed
    # was killed past 13 GB. The rows read again unchanged never reach the merge.
    people = [_rec({"id": i, "name": f"n{i}"}) for i in range(1, 9)]
    _load(lake, people, delete=delete)
    changed = mocker.spy(AzureBlobDestination, "_changed")
    merge = mocker.spy(DeltaTable, "merge")

    result, _ = _load(lake, people, delete=delete)
    assert (changed.spy_return, merge.call_count) == (0, 0)
    assert result.records_skipped == 8

    again = [*people[:6], _rec({"id": 7, "name": "changed"}), _rec({"id": 9, "name": "new"})]
    result, _ = _load(lake, again, delete=delete)
    # The changed row, the new one and, where rows are removed or marked, the one left out.
    assert (changed.spy_return, merge.call_count) == (given, 1)
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 1, 6)
    assert result.records_deleted == (0 if delete is DeleteStrategy.IGNORE else 1)
    live = [r for r in _rows(lake, columns=("id", "name", "_deleted_at")) if r[2] is None]
    kept = [(8, "n8")] if delete is DeleteStrategy.IGNORE else []
    assert [r[:2] for r in live] == [*((i, f"n{i}") for i in range(1, 7)), (7, "changed"), *kept, (9, "new")]


@pytest.mark.parametrize("delete", [DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE])
def test_a_snapshot_takes_a_row_with_no_value_in_a_column_that_joined_the_key(lake, delete):
    # No source row matches a NULL key, so no row given to the merge stands for it: the merge
    # itself still finds it.
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "city": "text"})
    ada = _rec({"id": 1, "name": "Ada", "city": "Oslo"})
    _load(lake, [ada, _rec({"id": 2, "name": None, "city": "Rome"})], schema=schema, delete=delete)
    result, _ = _load(lake, [ada], schema=schema, delete=delete, pk=["id", "name"])
    assert result.records_deleted == 1
    live = [r[:2] for r in _rows(lake, columns=("id", "name", "_deleted_at")) if r[2] is None]
    assert live == [(1, "Ada")]


@pytest.mark.parametrize("delete", list(DeleteStrategy))
def test_a_table_with_two_rows_of_one_key_is_still_written(lake, delete):
    # A table something else wrote can hold a key twice. The merge is given one row for a key
    # however many rows of the table have it: given two, delta-rs refuses the merge.
    _load(lake, [_rec({"id": i, "name": f"n{i}"}) for i in (1, 2, 3)], delete=delete)
    table = _table(lake)
    twice = table.to_pyarrow_table().filter(pa.compute.field("id") != 3)
    write_deltalake(table, twice.set_column(1, "name", pa.array(["n1", "other"])), mode="append")

    result, _ = _load(lake, [_rec({"id": 1, "name": "n1"}), _rec({"id": 3, "name": "new"})], delete=delete)

    # Key 1's rows are as the source has them and are left; key 2's are both the snapshot's to
    # take; key 3 is changed.
    assert (result.records_inserted, result.records_updated) == (0, 1)
    live = [r[:2] for r in _rows(lake, columns=("id", "name", "_deleted_at")) if r[2] is None]
    kept = [] if delete is not DeleteStrategy.IGNORE else [(2, "n2"), (2, "other")]
    assert live == [(1, "n1"), (1, "n1"), *kept, (3, "new")]
    assert result.records_deleted == (0 if delete is DeleteStrategy.IGNORE else 2)

    # A row of the key that differs is written; the one that doesn't keeps its time.
    stamps = sorted(r[1] for r in _rows(lake, columns=("id", "_extracted_at")) if r[0] == 1)
    result, _ = _load(
        lake, [_rec({"id": 1, "name": "n1"}), _rec({"id": 2, "name": "n2"})], delete=DeleteStrategy.IGNORE
    )
    assert [r for r in _rows(lake) if r[0] == 1] == [(1, "n1"), (1, "n1")]
    assert sorted(r[1] for r in _rows(lake, columns=("id", "_extracted_at")) if r[0] == 1) == stamps


def test_an_empty_snapshot_never_empties_the_table(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    for mode, delete in ((WriteMode.REPLACE, DeleteStrategy.IGNORE), (WriteMode.MERGE, DeleteStrategy.HARD_DELETE)):
        with pytest.raises(RuntimeError, match="refusing to remove the 1 rows"):
            _load(lake, [], write_mode=mode, delete=delete)
    assert _rows(lake) == [(1, "Ada")]
    result, _ = _load(lake, [])
    assert result.records_written == 0


def test_text_keys_differing_in_case_or_trailing_spaces_are_different_rows(lake):
    schema = SourceSchema(stream="users", columns={"id": "text", "name": "text"})
    _load(
        lake,
        [
            _rec({"id": "abc", "name": "lower"}),
            _rec({"id": "ABC", "name": "upper"}),
            _rec({"id": "abc ", "name": "spaced"}),
        ],
        schema=schema,
    )
    _load(lake, [_rec({"id": "abc", "name": "lower2"})], schema=schema)
    assert _rows(lake) == [("ABC", "upper"), ("abc", "lower2"), ("abc ", "spaced")]


def test_every_kind_of_value_lands_as_its_type(lake):
    schema = SourceSchema(
        stream="users",
        columns={
            "id": "integer",
            "price": "numeric(10,2)",
            "ratio": "double precision",
            "ok": "boolean",
            "day": "date",
            "at": "timestamp without time zone",
            "at_tz": "timestamp with time zone",
            "clock": "time without time zone",
            "ref": "uuid",
            "raw": "bytea",
            "tags": "text[]",
            "doc": "jsonb",
            "big": "numeric",
            "small": "smallint",
        },
    )
    ref = uuid.uuid4()
    _load(
        lake,
        [
            _rec(
                {
                    "id": 1,
                    "price": Decimal("12.34"),
                    "ratio": 0.5,
                    "ok": True,
                    "day": date(2026, 1, 2),
                    "at": datetime(2026, 1, 2, 3, 4, 5, 123456),
                    "at_tz": datetime(2026, 1, 2, 4, 4, 5, tzinfo=timezone(timedelta(hours=1))),
                    "clock": time(3, 4, 5),
                    "ref": ref,
                    "raw": b"\x00\xff",
                    "tags": ["a", "b"],
                    "doc": JsonText('{"n": 1.10}'),
                    "big": Decimal("12345678901234567890.5"),
                    "small": 7,
                }
            ),
            _rec({"id": 2}),
        ],
        schema=schema,
    )
    rows = sorted(_table(lake).to_pyarrow_table().to_pylist(), key=lambda r: r["id"])
    row = {k: v for k, v in rows[0].items() if k not in ("_extracted_at", "_deleted_at")}
    assert row == {
        "id": 1,
        "price": Decimal("12.34"),
        "ratio": 0.5,
        "ok": True,
        "day": date(2026, 1, 2),
        "at": datetime(2026, 1, 2, 3, 4, 5, 123456),
        "at_tz": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        "clock": "03:04:05",
        "ref": str(ref),
        "raw": b"\x00\xff",
        "tags": '["a", "b"]',
        "doc": '{"n": 1.10}',
        "big": Decimal("12345678901234567890.500000000000000000"),
        "small": 7,
    }
    assert all(v is None for k, v in rows[1].items() if k not in ("id", "_extracted_at"))
    assert _field(lake, "at").type == pa.timestamp("us")


def test_a_value_that_does_not_fit_names_its_column_never_the_value(lake):
    schema = SourceSchema(stream="users", columns={"id": "integer", "big": "numeric"})
    with pytest.raises(PipelineConfigError, match=r"column big doesn't fit .*decimal\(38,18\)") as caught:
        _load(lake, [_rec({"id": 1, "big": Decimal("123456789012345678901")})], schema=schema)
    assert "123456789012345678901" not in str(caught.value)


def test_the_staging_table_is_local_to_the_run_and_removed_with_it(lake):
    dest = _dest(lake)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    path = dest._stages[STAGING].path
    assert path.is_dir() and path.name.startswith(STAGING + "~")
    dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "Ada"})]))
    dest.close()
    assert not path.exists()
    # Nothing staged in the storage account.
    assert [b.name for b in lake.container_client.list_blobs() if "_dr_" in b.name] == []


def test_stale_staging_is_removed_unless_a_run_holds_it(lake):
    # A directory this version made is never in place without its lock, so an unlocked one goes
    # even while its pipeline is active (an earlier attempt). One an earlier version made ("-" in
    # its name) may be in place before its lock: kept while its pipeline is active.
    live, held = _dest(lake), _dest(lake)
    held.prepare_staging_table("_dr_staging_" + "b" * 32, "users", SCHEMA, PK)
    root = Path(held._stages["_dr_staging_" + "b" * 32].path.parent)
    crashed = root / ("_dr_staging_" + "c" * 32 + "-x")
    earlier = root / ("_dr_staging_" + "d" * 32 + "~x")
    legacy_active = root / ("_dr_staging_" + "d" * 32 + "-y")
    for path in (crashed, earlier, legacy_active):
        path.mkdir()
    try:
        assert live.cleanup_stale_staging_tables(["d" * 8 + "-" + "d" * 24]) == 2
        assert not crashed.exists() and not earlier.exists() and legacy_active.exists()
        assert held._stages["_dr_staging_" + "b" * 32].path.exists()
    finally:
        held.close()
        legacy_active.rmdir()


def test_the_table_goes_only_where_nothing_else_is(lake):
    lake.container_client.upload_blob("landing/file.csv", b"a,b\n")
    with pytest.raises(PipelineConfigError, match="holds files that aren't a Delta table"):
        _load(lake, [_rec({"id": 1, "name": "Ada"})], table="landing")
    _load(lake, [_rec({"id": 1, "name": "Ada"})], table="sales")
    with pytest.raises(PipelineConfigError, match="is inside the Delta table sales"):
        _load(lake, [_rec({"id": 1, "name": "Ada"})], table="sales/part")


def test_a_delta_table_already_there_is_written_to_as_it_is(lake):
    write_deltalake(
        lake.uri("users"),
        pa.table({"id": pa.array([1], pa.int32()), "name": ["Ada"], "extra": ["x"]}),
        storage_options=lake.options,
    )
    _, changes = _load(lake, [_rec({"id": 2, "name": "Bo"})])
    assert changes.changes == [] and changes.not_in_source == ["extra"]
    assert _rows(lake) == [(1, "Ada"), (2, "Bo")]


def test_dropping_the_table_deletes_its_folder_only(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})], table="users")
    _load(lake, [_rec({"id": 1, "name": "Ada"})], table="users2")
    dest = _dest(lake)
    dest.drop_final_table("users")
    names = [b.name for b in lake.container_client.list_blobs()]
    assert names and all(n.startswith("users2/") for n in names)
    dest.drop_final_table("never-written")


def test_namespaces_are_the_connections_container_else_the_accounts(lake):
    dest = _dest(lake)
    assert dest.list_namespaces() == ["data"]
    dest._container = None
    assert dest.list_namespaces() == ["data"]


def test_a_second_writer_from_the_same_version_is_refused_and_retried(lake, mocker):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    dest = _dest(lake)
    dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
    dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "Z"})]))
    stale = dest._table("users")
    _load(lake, [_rec({"id": 1, "name": "Bo"})])
    mocker.patch.object(dest, "_table", return_value=stale)
    try:
        with pytest.raises(RuntimeError, match="committed first"):
            dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _rows(lake) == [(1, "Bo")]


# CDC -----------------------------------------------------------------------------------------------


def _apply(lake, records, delete=DeleteStrategy.HARD_DELETE, full_snapshot=False, schema=SCHEMA):
    dest = _dest(lake)
    try:
        changes = dest.prepare_staging_table(STAGING, "users", schema, PK)
        dest.write_staging(STAGING, iter(records))
        return dest.apply_changes(STAGING, "users", PK, delete, full_snapshot=full_snapshot, refill=changes.refill)
    finally:
        dest.close()


def test_changes_upsert_and_delete(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result = _apply(
        lake,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2}, Operation.DELETE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
            _rec({"id": 4, "name": "x"}, Operation.INSERT),
            _rec({"id": 4}, Operation.DELETE),
            _rec({"id": 9}, Operation.DELETE),
        ],
    )
    assert _rows(lake) == [(1, "Ada2"), (3, "Cy")]
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (1, 1, 1)


def test_a_change_batch_writes_nothing_for_a_change_the_table_already_has(lake):
    # A batch replayed after a lost checkpoint, or an update to a column the pipeline doesn't copy.
    for delete in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE, DeleteStrategy.IGNORE):
        _apply(lake, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)], delete=delete)
        version, first = _table(lake).version(), _stamp(lake)
        result = _apply(lake, [_rec({"id": 1, "name": "Ada"}, Operation.UPDATE)], delete=delete)
        assert (result.records_inserted, result.records_updated, result.records_deleted) == (0, 0, 0), delete
        assert _table(lake).version() == version and _stamp(lake) == first


def test_ignore_skips_deletes_and_keeps_the_last_change_before_one(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    _apply(
        lake,
        [_rec({"id": 1, "name": "Ada2"}, Operation.UPDATE), _rec({"id": 1}, Operation.DELETE)],
        delete=DeleteStrategy.IGNORE,
    )
    assert _rows(lake) == [(1, "Ada2")]


def test_a_truncate_empties_the_table_in_the_same_commit_as_what_followed(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    before = _table(lake).version()
    _apply(
        lake,
        [
            _rec({"id": 5, "name": "early"}, Operation.INSERT),
            _rec({}, Operation.TRUNCATE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
        ],
    )
    assert _rows(lake) == [(3, "Cy")]
    assert _table(lake).version() == before + 1


def test_a_column_an_event_left_out_keeps_the_newest_value_sent(lake):
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "doc": "text"})
    _load(
        lake, [_rec({"id": 1, "name": "Ada", "doc": "big"}), _rec({"id": 2, "name": "Bo", "doc": "old"})], schema=schema
    )
    _apply(
        lake,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2, "name": "Bo", "doc": "new"}, Operation.UPDATE),
            _rec({"id": 2, "name": "Bo2"}, Operation.UPDATE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
        ],
        schema=schema,
    )
    assert _rows(lake, columns=("id", "name", "doc")) == [(1, "Ada2", "big"), (2, "Bo2", "new"), (3, "Cy", None)]


def test_a_full_snapshot_deletes_keys_it_lacks(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result = _apply(lake, [_rec({"id": 2, "name": "Bo"}, Operation.INSERT)], full_snapshot=True)
    assert _rows(lake) == [(2, "Bo")]
    assert result.records_deleted == 1


@pytest.mark.parametrize("delete, given", [(DeleteStrategy.IGNORE, 2), (DeleteStrategy.HARD_DELETE, 3)])
def test_a_change_batch_is_merged_only_from_the_rows_it_writes(lake, mocker, delete, given):
    people = [_rec({"id": i, "name": f"n{i}"}, Operation.INSERT) for i in range(1, 9)]
    _apply(lake, people, delete)
    changed = mocker.spy(AzureBlobDestination, "_changed")
    merge = mocker.spy(DeltaTable, "merge")

    _apply(lake, people, delete, full_snapshot=True)
    assert (changed.spy_return, merge.call_count) == (0, 0)

    again = [
        *people[:6],
        _rec({"id": 7, "name": "changed"}, Operation.UPDATE),
        _rec({"id": 9, "name": "new"}, Operation.INSERT),
        _rec({"id": 10}, Operation.DELETE),
    ]
    result = _apply(lake, again, delete, full_snapshot=True)
    # The changed row, the new one and, under HARD_DELETE, the one the snapshot lacks; never the
    # delete of a key the table doesn't have.
    assert (changed.spy_return, merge.call_count) == (given, 1)
    assert (result.records_inserted, result.records_updated) == (1, 1)
    kept = [(8, "n8")] if delete is DeleteStrategy.IGNORE else []
    assert _rows(lake) == [*((i, f"n{i}") for i in range(1, 7)), (7, "changed"), *kept, (9, "new")]


@pytest.mark.parametrize("delete", [DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE])
def test_an_empty_full_snapshot_never_empties_the_table(lake, delete):
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    version = _table(lake).version()
    for staged in ([], [_rec({"id": 1}, Operation.DELETE)]):
        with pytest.raises(RuntimeError, match="refusing to remove the 2 rows in users"):
            _apply(lake, staged, delete=delete, full_snapshot=True)
    assert _table(lake).version() == version


# #192: SOFT_DELETE on a change batch, in the merge's one commit.


def _marked(lake):
    return [(i, d is not None) for i, d in _rows(lake, columns=("id", "_deleted_at"))]


def test_soft_delete_marks_a_deleted_key_and_clears_a_returning_one(lake):
    soft = DeleteStrategy.SOFT_DELETE
    _apply(
        lake,
        [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)],
        delete=soft,
    )
    result = _apply(
        lake,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2}, Operation.DELETE),
            _rec({"id": 9}, Operation.DELETE),  # never in the table: left alone
        ],
        delete=soft,
    )
    assert _rows(lake) == [(1, "Ada2"), (2, "Bo")]
    assert _marked(lake) == [(1, False), (2, True)]
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (0, 1, 1)
    # Marked once: the time it was first deleted stays.
    marked = _rows(lake, columns=("id", "_deleted_at"))[1][1]
    result = _apply(lake, [_rec({"id": 2}, Operation.DELETE)], delete=soft)
    assert result.records_deleted == 0
    assert _rows(lake, columns=("id", "_deleted_at"))[1][1] == marked
    # Changed again after its delete, it is live again.
    _apply(lake, [_rec({"id": 2}, Operation.DELETE), _rec({"id": 2, "name": "Bo2"}, Operation.INSERT)], delete=soft)
    assert _rows(lake) == [(1, "Ada2"), (2, "Bo2")]
    assert _marked(lake) == [(1, False), (2, False)]


def test_soft_delete_marks_what_a_truncate_or_a_full_snapshot_lacks(lake):
    soft = DeleteStrategy.SOFT_DELETE
    _apply(
        lake, [_rec({"id": i, "name": n}, Operation.INSERT) for i, n in [(1, "Ada"), (2, "Bo"), (3, "Cy")]], delete=soft
    )
    before = _table(lake).version()
    result = _apply(lake, [_rec({}, Operation.TRUNCATE), _rec({"id": 2, "name": "Bo2"}, Operation.INSERT)], delete=soft)
    assert _marked(lake) == [(1, True), (2, False), (3, True)]
    assert (result.records_updated, result.records_deleted) == (1, 2)
    assert _table(lake).version() == before + 1
    result = _apply(lake, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)], delete=soft, full_snapshot=True)
    assert _marked(lake) == [(1, False), (2, True), (3, True)]
    assert result.records_deleted == 1


# Schema evolution ----------------------------------------------------------------------------------


def test_columns_are_added_widened_and_reported(lake):
    _load(
        lake,
        [_rec({"id": 1, "name": "Ada"})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "text", "n": "integer"},
        ),
    )
    _, changes = _load(
        lake,
        [_rec({"id": 2, "name": "Bo", "n": 1 << 40, "email": "b@x"})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "text", "n": "bigint", "email": "text"},
        ),
    )
    assert changes.changes == [
        {"column": "n", "change": "widened", "from": "integer", "to": "long"},
        {"column": "email", "change": "added", "to": "string"},
    ]
    assert _rows(lake, columns=("id", "n", "email")) == [(1, None, None), (2, 1 << 40, "b@x")]
    # A narrower source type keeps the wider column; a column the source dropped is reported.
    _, changes = _load(
        lake,
        [_rec({"id": 3, "n": 5})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "n": "integer"},
        ),
    )
    assert changes.changes == [] and changes.not_in_source == ["name", "email"]
    assert _field(lake, "n").type == pa.int64()


def test_an_incompatible_change_stops_by_default(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    with pytest.raises(PipelineConfigError, match=r"users.name: string -> integer \(not a safe widening\)"):
        _load(
            lake,
            [_rec({"id": 1, "name": 7})],
            schema=SourceSchema(stream="users", columns={"id": "integer", "name": "integer"}),
        )


def test_rebuild_converts_in_place_when_every_value_round_trips(lake):
    _load(lake, [_rec({"id": 1, "name": "7"}), _rec({"id": 2, "name": None})])
    _, changes = _load(
        lake,
        [_rec({"id": 3, "name": 8})],
        policy=REBUILD,
        schema=SourceSchema(stream="users", columns={"id": "integer", "name": "integer"}),
    )
    assert changes.changes == [{"column": "name", "change": "converted", "from": "string", "to": "integer"}]
    assert changes.refill == []
    assert _rows(lake) == [(1, 7), (2, None), (3, 8)]


@pytest.mark.parametrize(
    "old, value, new, refilled",
    [
        ("timestamp without time zone", datetime(2026, 1, 2, 3, 4), "bigint", 7),
        ("date", date(2026, 1, 2), "integer", 7),
        ("bigint", 1_700_000_000_000_000, "timestamp without time zone", datetime(2026, 1, 2)),
        ("integer", 20_000, "date", date(2026, 1, 2)),
    ],
)
def test_rebuild_never_turns_a_date_or_time_into_a_number_or_back(lake, old, value, new, refilled):
    # pyarrow casts between them as microseconds or days since 1970, and back to the same value.
    _load(
        lake, [_rec({"id": 1, "at": value})], schema=SourceSchema(stream="users", columns={"id": "integer", "at": old})
    )
    _, changes = _load(
        lake,
        [_rec({"id": 1, "at": refilled})],
        policy=REBUILD,
        schema=SourceSchema(stream="users", columns={"id": "integer", "at": new}),
    )
    (change,) = changes.changes
    assert change["change"] == "kept_as" and changes.refill == ["at"]
    assert _rows(lake, columns=("id", "at", change["kept_as"])) == [(1, refilled, value)]


@pytest.mark.parametrize("stored", ["abc", "007"])
def test_rebuild_keeps_values_it_cannot_convert_and_refills_under_append(lake, stored):
    _load(lake, [_rec({"id": 1, "name": stored})], write_mode=WriteMode.APPEND)
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "integer"})
    dest = _dest(lake)
    changes = dest.prepare_staging_table(STAGING, "users", schema, PK, type_change=REBUILD)
    dest.close()
    kept = changes.changes[0]["kept_as"]
    assert changes.changes[0]["change"] == "kept_as" and changes.refill == ["name"]
    assert _mark(lake, kept).startswith("DataRoute: kept") and _mark(lake, "name").startswith("DataRoute: refilling")
    assert _rows(lake, columns=("id", "name", kept)) == [(1, None, stored)]
    # The next run reads in full and fills the new column, APPEND included, then clears its marker.
    result, changes = _load(
        lake,
        [_rec({"id": 1, "name": 7}), _rec({"id": 2, "name": 8})],
        schema=schema,
        write_mode=WriteMode.APPEND,
        policy=REBUILD,
    )
    assert changes.refill == ["name"]
    assert (result.records_inserted, result.records_updated) == (1, 1)
    assert _rows(lake, columns=("id", "name", kept)) == [(1, 7, stored), (2, 8, None)]
    assert _mark(lake, "name") == "" and _mark(lake, kept).startswith("DataRoute: kept")
    _, changes = _load(lake, [_rec({"id": 1, "name": 7})], schema=schema, write_mode=WriteMode.APPEND, policy=REBUILD)
    assert changes.refill == [] and changes.not_in_source == []


def test_a_rebuild_still_owed_is_found_again_by_the_next_run(lake):
    _load(lake, [_rec({"id": 1, "name": "abc"})])
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "integer"})
    dest = _dest(lake)
    dest.prepare_staging_table(STAGING, "users", schema, PK, type_change=REBUILD)
    dest.close()  # the run dies before its merge
    _, changes = _load(lake, [_rec({"id": 1, "name": 1})], schema=schema, policy=REBUILD)
    assert changes.changes == [] and changes.refill == ["name"]


def test_rebuild_never_touches_a_key_column(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    with pytest.raises(PipelineConfigError, match="part of the primary key"):
        _load(
            lake,
            [_rec({"id": "a", "name": "Ada"})],
            policy=REBUILD,
            schema=SourceSchema(stream="users", columns={"id": "text", "name": "text"}),
        )


def test_a_key_column_the_table_lacks_is_refused(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    with pytest.raises(PipelineConfigError, match="has no column code"):
        _load(
            lake,
            [_rec({"id": 1, "code": "a", "name": "Ada"})],
            pk=["id", "code"],
            schema=SourceSchema(stream="users", columns={"id": "integer", "code": "text", "name": "text"}),
        )


def test_a_column_with_any_name_is_written(lake):
    schema = SourceSchema(stream="users", columns={"id": "integer", 'my "odd", col=1': "text"})
    _load(lake, [_rec({"id": 1, 'my "odd", col=1': "v"})], schema=schema)
    _load(lake, [_rec({"id": 1, 'my "odd", col=1': "w"})], schema=schema)
    assert _rows(lake, columns=("id", 'my "odd", col=1')) == [(1, "w")]


# End to end: Postgres into Delta through the executor, read back through the Blob source -------


def test_a_postgres_table_lands_in_delta_and_reads_back_through_the_blob_source(
    lake, pg_config, session, tenant, mocker
):
    import psycopg2

    from ferryman.connectors.registry import ConnectorRegistry
    from ferryman.connectors.sources.azure_blob import AzureBlobSource
    from ferryman.connectors.sources.postgres import PostgresSource
    from ferryman.db.models.connection import Connection
    from ferryman.db.models.pipeline import Pipeline
    from ferryman.enums import PipelineStatus, ReadStrategy, RunStatus, ScheduleType
    from ferryman.worker.executor import RunExecutor

    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src")
        cur.execute("CREATE TABLE src.users (id int PRIMARY KEY, name text, price numeric(10,2), seen timestamptz)")
        cur.execute("INSERT INTO src.users VALUES (1, 'Ada', 9.50, '2026-01-02 03:04:05+00'), (2, NULL, NULL, NULL)")
    src.close()

    def offline(self, config):
        self._account, self._sas, self._container = "acct", config["sas_token"], config.get("container")
        self._service = lake.storage

    mocker.patch.object(AzureBlobDestination, "connect", offline)
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="lake",
        connector="azureblob",
        config={"account": "acct", "container": "data", "sas_token": lake.sas},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="to-delta",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
        target_config={"table": "crm/users"},
        read_strategy=ReadStrategy.FULL_LOAD,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.HARD_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    run = claimed_run(session, pipeline)
    registry = ConnectorRegistry()
    registry.register_source(PostgresSource)
    registry.register_destination(AzureBlobDestination)

    RunExecutor(session=session, registry=registry, worker_id="w0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.records_written == 2
    assert _rows(lake, "crm/users", ("id", "name", "price", "seen")) == [
        (1, "Ada", Decimal("9.50"), datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)),
        (2, None, None, None),
    ]
    assert not list((Path(os.environ.get("TMPDIR", "/tmp")) / "ferryman-staging").glob(f"*{pipeline.id.hex}*"))

    # What Ferryman wrote, Ferryman reads: the table through the Blob Storage source.
    source = AzureBlobSource()
    source._account, source._sas = "acct", lake.sas
    mocker.patch.object(
        AzureBlobSource, "_delta_location", lambda self, container, folder: (lake.uri(folder), lake.options)
    )
    schema = source._discover_delta("data", "crm/users")
    assert {c: schema.columns[c] for c in ("id", "name", "price", "seen")} == {
        "id": "integer",
        "name": "text",
        "price": "numeric(10,2)",
        "seen": "timestamp with time zone",
    }
    rows = sorted(r.data["id"] for r in source._extract_delta("data", "crm/users", schema, None))
    assert rows == [1, 2]


def test_a_column_that_leaves_the_key_accepts_empty_values(lake):
    # Key columns are made NOT NULL and the rest nullable; after a key edit the old key column kept
    # NOT NULL, and a row without it failed the write (#133, checked for Delta).
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    assert _field(lake, "id").nullable is False

    _load(lake, [_rec({"id": None, "name": "Bo"})], pk=["name"])

    assert _field(lake, "id").nullable is True
    assert {(r["id"], r["name"]) for r in _table(lake).to_pyarrow_table().to_pylist()} == {(1, "Ada"), (None, "Bo")}


def test_a_column_that_leaves_the_key_in_a_run_that_rewrites_the_table_accepts_empty_values(lake):
    # A widening rewrites the table: the old key column's loosened field goes into that rewrite.
    _load(lake, [_rec({"id": 1, "name": "Ada"})])

    _load(
        lake,
        [_rec({"id": None, "name": "Bo"})],
        pk=["name"],
        schema=SourceSchema(stream="users", columns={"id": "bigint", "name": "text"}),
    )

    assert (_field(lake, "id").nullable, _field(lake, "id").type) == (True, pa.int64())
    assert {(r["id"], r["name"]) for r in _table(lake).to_pyarrow_table().to_pylist()} == {(1, "Ada"), (None, "Bo")}


def test_a_row_with_no_key_value_is_refused_naming_the_column_never_its_values(lake):
    # The key is NOT NULL: delta-rs refused the row, previewing its values in the run's error.
    _load(lake, [_rec({"id": 1, "name": "Ada"})])

    with pytest.raises(PipelineConfigError, match=r"no value in id, part of the pipeline's key") as caught:
        _load(lake, [_rec({"id": None, "name": "SECRET"})])

    assert "SECRET" not in str(caught.value) and "SECRET" not in headline(str(caught.value))
    assert _rows(lake) == [(1, "Ada")]


def test_a_row_with_no_value_in_a_column_that_joined_the_key_is_refused(lake):
    # #174: a column that joins the key stays nullable, and t.k = s.k never matches NULL: the row
    # was inserted again on every run.
    _load(lake, [_rec({"id": 1, "name": "Ada"})])

    with pytest.raises(PipelineConfigError, match=r"no value in name, part of the pipeline's key"):
        _load(lake, [_rec({"id": 2, "name": None})], pk=["id", "name"])

    assert _rows(lake) == [(1, "Ada")]


def test_a_row_breaking_a_constraint_of_a_table_already_there_names_no_value(lake):
    write_deltalake(
        lake.uri("users"), pa.table({"id": pa.array([1], pa.int32()), "name": ["Ada"]}), storage_options=lake.options
    )
    _table(lake).alter.add_constraint({"positive": "id > 0"})

    with pytest.raises(PipelineConfigError, match="breaks a NOT NULL column or a constraint") as caught:
        _load(lake, [_rec({"id": -5, "name": "SECRET"})])

    assert "SECRET" not in str(caught.value) and "-5" not in str(caught.value)
    assert "SECRET" not in headline(str(caught.value))


def test_a_column_missing_from_staging_keeps_its_values(lake):
    # One the pipeline stopped copying (#210), or that left the source: a row updated without it
    # keeps its value, and a row inserted since has none.
    wide = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "secret": "text"})
    _load(lake, [_rec({"id": 1, "name": "Ada", "secret": "s1"})], schema=wide)
    _load(lake, [_rec({"id": 1, "name": "Ann"}), _rec({"id": 2, "name": "Bo"})])
    assert _rows(lake, columns=("id", "name", "secret")) == [(1, "Ann", "s1"), (2, "Bo", None)]


# --- the catalog (#214) -------------------------------------------------------------------------


def test_the_catalog_names_delta_types_as_the_tables_own_schema_does(lake):
    nested = pa.table(
        {
            "id": pa.array([1], pa.int64()),
            "tags": pa.array([[1, 2]], pa.list_(pa.int32())),
            "attrs": pa.array([[("a", 1.5)]], pa.map_(pa.string(), pa.float64())),
            "spot": pa.array([{"x": 1, "y": "b"}], pa.struct([("x", pa.int16()), ("y", pa.string())])),
        }
    )
    write_deltalake(lake.uri("nested"), nested, storage_options=lake.options)
    table = _dest(lake).describe_table("data", "nested")
    assert [(c.name, c.type) for c in table.columns] == [
        ("id", "long"),
        ("tags", "array<integer>"),
        ("attrs", "map<string,double>"),
        ("spot", "struct<x:short,y:string>"),
    ]


def test_the_catalog_describes_a_delta_table_and_knows_one_it_lacks(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    dest = _dest(lake)
    table = dest.describe_table("data", "users")
    assert dest.describe_table("data", "gone") is None
    assert [(c.name, c.type, c.nullable) for c in table.columns] == [
        ("id", "integer", False),
        ("name", "string", True),
        ("_extracted_at", "timestamp", False),
        ("_deleted_at", "timestamp", True),
    ]
    assert (table.key, table.rows, table.bytes) == ([], None, None)


@pytest.mark.parametrize(
    "write_mode, delete",
    [
        (WriteMode.MERGE, DeleteStrategy.IGNORE),
        (WriteMode.APPEND, DeleteStrategy.IGNORE),
        (WriteMode.REPLACE, DeleteStrategy.IGNORE),
        (WriteMode.MERGE, DeleteStrategy.SOFT_DELETE),
    ],
)
def test_a_table_something_else_made_gets_the_curated_columns(lake, write_mode, delete, monkeypatch):
    # #256: only the source's columns were reconciled. On a table made by Spark, delta-rs dropped
    # _extracted_at from the merge without a word, and SOFT_DELETE failed on
    # "No field named t._deleted_at". _deleted_at only for a pipeline that soft-deletes (#450).
    soft = delete == DeleteStrategy.SOFT_DELETE
    made_with(monkeypatch, AzureBlobDestination, curated_columns=frozenset({"_deleted_at"} if soft else ()))
    write_deltalake(
        lake.uri("users"),
        pa.table({"id": pa.array([1, 2], pa.int32()), "name": ["Ada", "Bob"]}),
        storage_options=lake.options,
    )

    _, changes = _load(
        lake, [_rec({"id": 1, "name": "Ada2"}), _rec({"id": 3, "name": "Cy"})], write_mode=write_mode, delete=delete
    )

    # Ferryman's own columns are no change of the source's.
    assert changes.changes == []
    rows = {r["id"]: r for r in _table(lake).to_pyarrow_table().to_pylist()}
    curated = {"_extracted_at", "_deleted_at"} if soft else {"_extracted_at"}
    assert set(rows[3]) == {"id", "name"} | curated
    assert rows[3]["_extracted_at"] is not None and rows[3].get("_deleted_at") is None
    if write_mode == WriteMode.MERGE:
        assert rows[1]["name"] == "Ada2" and rows[1]["_extracted_at"] is not None
    if delete == DeleteStrategy.SOFT_DELETE:
        # The row the snapshot no longer has is marked, where the read of t._deleted_at failed.
        assert rows[2]["_deleted_at"] is not None
    elif write_mode != WriteMode.REPLACE:
        # A row it never wrote has no stamp: the column is nullable for those.
        assert rows[2]["_extracted_at"] is None
    described = _dest(lake).describe_table("data", "users")
    assert curated <= {c.name for c in described.columns}


@pytest.mark.parametrize(
    "delete, counts",
    [
        # inserted, updated, deleted, skipped
        (DeleteStrategy.HARD_DELETE, (1, 1, 1, 3)),
        (DeleteStrategy.SOFT_DELETE, (1, 1, 1, 3)),
        (DeleteStrategy.IGNORE, (1, 1, 0, 4)),
    ],
)
def test_a_change_batch_counts_the_events_that_wrote_nothing(lake, delete, counts):
    # #245: a change batch reported no skipped rows at all. It counts the events that wrote
    # nothing, as a full load does: here the unchanged update of 2, the insert of 4 its update
    # replaced, the delete of 9 the table never had, and under IGNORE the delete of 3 as well.
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"}), _rec({"id": 3, "name": "Cy"})])

    result = _apply(
        lake,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2, "name": "Bo"}, Operation.UPDATE),
            _rec({"id": 4, "name": "x"}, Operation.INSERT),
            _rec({"id": 4, "name": "y"}, Operation.UPDATE),
            _rec({"id": 3}, Operation.DELETE),
            _rec({"id": 9}, Operation.DELETE),
        ],
        delete=delete,
    )

    assert (result.records_inserted, result.records_updated, result.records_deleted, result.records_skipped) == counts


def test_the_rows_a_truncate_removes_are_not_taken_off_the_skipped_count(lake):
    # One event removes many: the update before it and the TRUNCATE itself wrote nothing.
    _load(lake, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"}), _rec({"id": 3, "name": "Cy"})])

    result = _apply(
        lake,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({}, Operation.TRUNCATE),
            _rec({"id": 5, "name": "Eve"}, Operation.INSERT),
        ],
    )

    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (1, 3, 2)


def test_a_delete_after_a_truncate_removes_nothing_of_its_own(lake):
    # Review of #355: the row is the TRUNCATE's to remove, so both events wrote nothing. It was
    # counted as the delete's, against the table as it was before the truncate.
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    result = _apply(lake, [_rec({}, Operation.TRUNCATE), _rec({"id": 1}, Operation.DELETE)])
    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (0, 1, 2)


def test_seven_fractional_digits_are_cut_to_six_in_a_timestamp_and_a_time(lake):
    # #264: a Delta timestamp keeps microseconds, cut as before; a time is a string there, still of
    # six digits at most, since a key written so must stay that key (review of #438).
    from ferryman.connectors.sources.azure_sql import _exact_value

    schema = SourceSchema(
        stream="users",
        columns={"id": "integer", "ts": "timestamp(7) without time zone", "t": "time(7) without time zone"},
    )
    row = {"id": 1, "ts": _exact_value("2024-01-02 03:04:05.9999995"), "t": _exact_value("03:04:05.9999995")}
    _load(lake, [_rec(row)], schema=schema)
    assert _rows(lake, columns=("ts", "t")) == [(datetime(2024, 1, 2, 3, 4, 5, 999999), "03:04:05.999999")]
    assert AzureBlobDestination.lossy_columns(schema.columns, ["ts"]) == [
        {
            "column": "ts",
            "kind": "FRACTION_CUT",
            "from": "timestamp(7) without time zone",
            "to": "timestamp_ntz",
            "key": True,
        },
        {"column": "t", "kind": "FRACTION_CUT", "from": "time(7) without time zone", "to": "string", "key": False},
    ]


def test_a_time_key_written_before_seven_digits_were_read_stays_the_same_key(lake):
    # Review of #438: written as seven digits, a time key read again was another string, and a
    # MERGE inserted the row a second time.
    from datetime import time as clock

    from ferryman.connectors.sources.azure_sql import _exact_value

    before = SourceSchema(stream="users", columns={"t": "time without time zone", "name": "text"})
    _load(lake, [_rec({"t": clock(3, 4, 5, 123456), "name": "a"})], schema=before, pk=["t"])
    seven = SourceSchema(stream="users", columns={"t": "time(7) without time zone", "name": "text"})
    result, _ = _load(lake, [_rec({"t": _exact_value("03:04:05.1234567"), "name": "b"})], schema=seven, pk=["t"])
    assert (result.records_inserted, result.records_updated) == (0, 1)
    assert _rows(lake, columns=("t", "name")) == [("03:04:05.123456", "b")]


def test_lossy_columns_names_a_numeric_rounded_to_its_decimal():
    columns = {"free": "numeric", "fine": "numeric(12,4)", "deep": "numeric(60,40)", "ts": "timestamp with time zone"}
    assert AzureBlobDestination.lossy_columns(columns, []) == [
        {"column": "free", "kind": "NUMERIC_ROUNDED", "from": "numeric", "to": "decimal(38,18)", "key": False},
        {"column": "deep", "kind": "NUMERIC_ROUNDED", "from": "numeric(60,40)", "to": "decimal(38,38)", "key": False},
    ]


def test_a_drop_that_fails_part_way_is_finished_by_the_next(lake, mocker):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    dest = _dest(lake)
    delete, calls = dest._service.delete, []

    def failing(container, name):
        calls.append(name)
        if len(calls) == 2:
            raise ConnectionError("Could not reach Azure Storage")
        delete(container, name)

    dest._service.delete = failing
    with pytest.raises(ConnectionError):
        dest.drop_final_table("users")
    dest._service.delete = delete
    dest.drop_final_table("users")
    assert not list(lake.container_client.list_blobs())


def test_a_column_kept_aside_never_takes_a_new_source_columns_name(lake):
    _load(lake, [_rec({"id": 1, "name": "Ada"})])
    taken = _kept_name("name", set())
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "integer", taken: "text"})
    _, changes = _load(lake, [_rec({"id": 1, "name": 5, taken: "x"})], schema=schema, policy=REBUILD)
    kept = next(c["kept_as"] for c in changes.changes if c["change"] == "kept_as")
    assert kept != taken
    assert _rows(lake, columns=("id", "name", taken, kept)) == [(1, 5, "x", "Ada")]


def test_a_store_that_goes_away_during_a_write_is_retried():
    from deltalake.exceptions import DeltaError

    # What deltalake raised from a merge, with the server stopped under it.
    gone = (
        "Generic DeltaTable error: Parquet error: Failed to fetch metadata for file t/part-0.parquet: Object Store "
        "error: Generic MicrosoftAzure error: Error performing GET http://127.0.0.1/x in 102ms - HTTP error"
    )
    with pytest.raises(ConnectionError, match="Could not reach the Delta table users on Azure Storage"):
        with _writing("users", "Azure Storage"):
            raise DeltaError(gone)
