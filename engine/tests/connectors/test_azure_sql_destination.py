import json
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest

from ferryman.connectors.base import JsonText, SourceSchema
from ferryman.connectors.destinations.azure_sql import (
    AzureSqlDestination,
    _is_widening,
    _kept_name,
    _target_type,
    _text,
    _unique_index_name,
)
from ferryman.enums import DeleteStrategy, Operation, ParameterType, TypeChangePolicy, WriteMode
from ferryman.errors import PipelineConfigError
from ferryman.parameters import Value
from ferryman.records import Record
from tests.made import claimed_run, made_with


@pytest.fixture(autouse=True)
def _soft_deleting(monkeypatch):
    # These tests were written against tables that have _deleted_at, which a destination now adds
    # only for a pipeline that soft-deletes (#450): every instance here writes it, unless a test
    # sets curated_columns itself. The rule per strategy is in test_destination_contract.py.
    made_with(monkeypatch, AzureSqlDestination, curated_columns=frozenset({"_deleted_at"}))


STAGING = "_dr_staging_testpipeline"
PK = ["id"]
SCHEMA = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
REBUILD = TypeChangePolicy.REBUILD


# Unit: types, widening, values, names ------------------------------------------------------


@pytest.mark.parametrize(
    "pg, key, sql",
    [
        ("integer", False, "int"),
        ("smallint", False, "smallint"),
        ("bigint", False, "bigint"),
        ("numeric(10,2)", False, "decimal(10,2)"),
        ("numeric", False, "decimal(38,18)"),
        ("numeric(50,4)", False, "decimal(38,4)"),
        ("real", False, "real"),
        ("double precision", False, "float"),
        ("boolean", False, "bit"),
        ("character varying(20)", False, "nvarchar(20)"),
        ("character varying(9000)", False, "nvarchar(max)"),
        ("character(3)", False, "nchar(3)"),
        ("text", False, "nvarchar(max)"),
        ("text", True, "nvarchar(450)"),
        ("character varying(1000)", True, "nvarchar(450)"),
        ("character varying(20)", True, "nvarchar(20)"),
        ("bytea", False, "varbinary(max)"),
        ("bytea", True, "varbinary(900)"),
        ("date", False, "date"),
        ("timestamp without time zone", False, "datetime2(6)"),
        ("timestamp(3) without time zone", False, "datetime2(3)"),
        ("timestamp with time zone", False, "datetimeoffset(6)"),
        ("time without time zone", False, "time(6)"),
        ("time with time zone", False, "nvarchar(max)"),
        ("uuid", False, "uniqueidentifier"),
        ("jsonb", False, "nvarchar(max)"),
        ("integer[]", False, "nvarchar(max)"),
        ("interval", False, "nvarchar(max)"),
    ],
)
def test_each_source_type_has_a_sql_server_type(pg, key, sql):
    assert _target_type(pg, key=key) == sql


@pytest.mark.parametrize(
    "current, target, wider",
    [
        ("int", "bigint", True),
        ("bigint", "int", False),
        ("int", "decimal(12,2)", True),
        ("int", "decimal(10,2)", False),
        ("decimal(10,2)", "decimal(12,2)", True),
        ("decimal(10,2)", "decimal(10,3)", False),
        ("nvarchar(10)", "nvarchar(20)", True),
        ("nvarchar(10)", "nvarchar(max)", True),
        ("nvarchar(max)", "nvarchar(10)", False),
        ("nchar(3)", "nvarchar(3)", True),
        # #255: Unicode text holds a code page's, never the other way.
        ("varchar(50)", "nvarchar(50)", True),
        ("varchar(50)", "nvarchar(max)", True),
        ("varchar(100)", "nvarchar(50)", False),
        ("nvarchar(50)", "varchar(100)", False),
        ("nvarchar(50)", "varchar(max)", False),
        ("varchar(10)", "varchar(20)", True),
        ("real", "float", True),
        ("datetime2(3)", "datetime2(6)", True),
        ("datetime2(6)", "datetime2(3)", False),
        ("int", "nvarchar(max)", False),
    ],
)
def test_widening_follows_the_postgres_rules(current, target, wider):
    assert _is_widening(current, target) is wider


def test_values_are_staged_as_the_text_convert_reads():
    assert _text(None) is None
    assert _text(True) == "1" and _text(False) == "0"
    assert _text(Decimal("1E+3")) == "1000"
    assert _text(datetime(2026, 1, 2, 3, 4, 5, 6)) == "2026-01-02T03:04:05.000006"
    assert _text(b"\x00\xff") == "0x00ff"
    assert _text([1, "a"]) == '[1, "a"]'
    assert _text(JsonText('{"a": 1.10}')) == '{"a": 1.10}'


def test_a_decimal_of_all_38_digits_is_staged_whole_and_one_digit_more_is_refused():
    from ferryman.connectors.destinations.azure_sql import _as_decimal

    widest = "99999999999999999999.999999999999999999"
    assert _as_decimal(38, 18)(widest) == Decimal(widest) == _as_decimal(38, 18)(Decimal(widest))
    assert _as_decimal(38, 0)(-(10**38 - 1)) == Decimal(-(10**38 - 1))
    assert _as_decimal(38, 18)("0.0000000000000000005") == Decimal("0.000000000000000001")
    for past in ("100000000000000000000", "99999999999999999999.9999999999999999995"):
        with pytest.raises(ValueError):
            _as_decimal(38, 18)(past)


def test_kept_names_fit_128_characters_and_never_collide():
    day = date(2026, 10, 28)
    assert _kept_name("price", set(), day) == "price_before_20261028"
    assert _kept_name("price", {"price_before_20261028"}, day) == "price_before_20261028_2"
    name = _kept_name("c" * 200, set(), day)
    assert len(name) == 128 and name.endswith("_before_20261028")


class _FakePyodbc:
    pooling = True

    def __init__(self):
        self.calls = []

    def connect(self, connection_string, **kwargs):
        self.calls.append((connection_string, kwargs, self.pooling))
        return type("Conn", (), {"add_output_converter": lambda *a: None})()


@pytest.mark.parametrize("token", [None, "the-token"])
def test_connect_checks_the_server_as_a_destination_and_signs_in_as_the_source_does(monkeypatch, token):
    import sys

    from ferryman.connectors.destinations import azure_sql
    from ferryman.connectors.sqlserver import _access_token

    fake = _FakePyodbc()
    checked = []
    monkeypatch.setitem(sys.modules, "pyodbc", fake)
    monkeypatch.setattr(azure_sql, "check_endpoint", lambda *a, **kw: checked.append((a, kw)))
    dest = AzureSqlDestination()
    dest.cloud_token = token
    config = {"server": "prod.database.windows.net", "database": "app"}
    dest.connect(config if token else {**config, "user": "sa", "password": "p"})
    # The control-plane server is refused unless the deployment allows it as a destination.
    assert checked == [(("prod.database.windows.net", 1433), {"destination": True})]
    connection_string, kwargs, pooling = fake.calls[0]
    assert pooling is False
    if token:
        assert kwargs["attrs_before"] == {1256: _access_token("the-token")}
        assert "UID=" not in connection_string
    else:
        assert "attrs_before" not in kwargs


# Integration: a real SQL Server -----------------------------------------------------------


@pytest.fixture
def cfg(mssql_config):
    # Each test writes in a schema of its own.
    schema = f"t_{uuid.uuid4().hex[:12]}"
    conn = _connect(mssql_config)
    conn.cursor().execute(f"CREATE SCHEMA {schema}")
    conn.close()
    return {**mssql_config, "schema": schema}


def _connect(config):
    import pyodbc

    return pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER={config['server']},{config['port']};DATABASE={config['database']};"
        f"UID={config['user']};PWD={{{config['password']}}};Encrypt=no;TrustServerCertificate=yes;",
        autocommit=True,
    )


def _sql(cfg, statement, *params):
    conn = _connect(cfg)
    cur = conn.cursor()
    cur.execute(statement.replace("{s}", cfg["schema"]), *params)
    try:
        rows = [tuple(r) for r in cur.fetchall()]
    except Exception:
        rows = None
    conn.close()
    return rows


def _type(cfg, table, column):
    from ferryman.connectors.destinations.azure_sql import _format_type

    (row,) = _sql(
        cfg,
        "SELECT COALESCE(TYPE_NAME(c.system_type_id), TYPE_NAME(c.user_type_id)), c.max_length, c.precision, "
        "c.scale FROM sys.columns c "
        "WHERE c.object_id = OBJECT_ID(?) AND c.name = ?",
        f"{cfg['schema']}.{table}",
        column,
    )
    return _format_type(*row)


def _mark(cfg, table, column):
    rows = _sql(
        cfg,
        "SELECT CAST(ep.value AS nvarchar(4000)) FROM sys.extended_properties ep "
        "JOIN sys.columns c ON c.object_id = ep.major_id AND c.column_id = ep.minor_id "
        "WHERE ep.class = 1 AND ep.name = 'DataRoute' AND ep.major_id = OBJECT_ID(?) AND c.name = ?",
        f"{cfg['schema']}.{table}",
        column,
    )
    return rows[0][0] if rows else None


def _rec(data, operation=None):
    return Record(stream="users", data=data, extracted_at=datetime.now(timezone.utc), operation=operation)


def _dest(cfg):
    dest = AzureSqlDestination()
    dest.connect(cfg)
    return dest


def _load(
    cfg,
    records,
    schema=SCHEMA,
    write_mode=WriteMode.MERGE,
    delete=DeleteStrategy.IGNORE,
    policy=TypeChangePolicy.STOP,
    pk=PK,
    table="users",
):
    dest = _dest(cfg)
    try:
        changes = dest.prepare_staging_table(STAGING, table, schema, pk, type_change=policy)
        dest.write_staging(STAGING, iter(records))
        result = dest.merge_to_final(STAGING, table, pk, write_mode, delete, refill=changes.refill)
    finally:
        dest.close()
    return result, changes


def _users(cfg):
    return sorted(_sql(cfg, "SELECT id, name FROM {s}.users"))


def test_it_is_registered_as_a_destination():
    from ferryman.connectors.registry import get_registry

    assert isinstance(get_registry().get_destination("azuresql"), AzureSqlDestination)


def test_merge_inserts_updates_and_keeps_the_newest_row_of_a_batch(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result, _ = _load(
        cfg,
        [
            _rec({"id": 2, "name": "Bob"}),
            _rec({"id": 3, "name": "Cy"}),
            _rec({"id": 3, "name": "Cyd"}),
        ],
    )
    assert _users(cfg) == [(1, "Ada"), (2, "Bob"), (3, "Cyd")]
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 1, 1)


def _recorded(monkeypatch):
    ran = []
    run = AzureSqlDestination._run

    def recording(self, sql, *params):
        ran.append(sql)
        return run(self, sql, *params)

    monkeypatch.setattr(AzureSqlDestination, "_run", recording)
    return ran


def test_a_key_staged_as_its_type_is_merged_from_staging_indexed_after_the_load(cfg, monkeypatch):
    # No copy of every row into a temporary table, and no conversion: staging is the latest rows
    # once it is indexed, uniquely, on the key.
    ran = _recorded(monkeypatch)
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    index = next(i for i, sql in enumerate(ran) if sql.startswith("CREATE UNIQUE INDEX dr_staged_key ON"))
    assert ran[index].endswith(f"[{STAGING}] ([id])")
    assert not any(sql.startswith("CREATE") and "INDEX" in sql for sql in ran[:index])
    written = [sql for sql in ran[index:] if sql.startswith(("UPDATE f", "INSERT INTO"))]
    # But for the bytes an update compares text by (_differs).
    assert len(written) == 2 and not any("CONVERT(int" in sql or "CONVERT(nvarchar" in sql for sql in written)
    assert all("#dr_latest" not in sql or sql.startswith("DROP TABLE IF EXISTS") for sql in ran)
    assert _users(cfg) == [(1, "Ada"), (2, "Bo")]


def test_a_key_staged_twice_leaves_its_newest_row_before_staging_is_indexed(cfg, monkeypatch):
    ran = _recorded(monkeypatch)
    result, _ = _load(
        cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"}), _rec({"id": 1, "name": "Ann"})]
    )
    made = [i for i, sql in enumerate(ran) if sql.startswith("CREATE UNIQUE INDEX dr_staged_key ON")]
    removed = [i for i, sql in enumerate(ran) if sql.startswith("DELETE s FROM")]
    assert len(made) == 2 and len(removed) == 1 and made[0] < removed[0] < made[1]
    assert _users(cfg) == [(1, "Ann"), (2, "Bo")]
    assert (result.records_inserted, result.records_skipped) == (2, 1)


def test_a_key_staged_as_text_is_converted_into_a_temporary_table_indexed_by_the_key(cfg, monkeypatch):
    # Two texts of one datetimeoffset are one key only once converted. Without the index a first
    # load's insert was planned against a heap with no statistics on its key.
    schema = SourceSchema(stream="users", columns={"id": "timestamp with time zone", "name": "text"})
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    ran = _recorded(monkeypatch)
    result, _ = _load(
        cfg,
        [_rec({"id": at, "name": "Ada"}), _rec({"id": at.astimezone(timezone(timedelta(hours=5))), "name": "Ann"})],
        schema,
    )
    index = next(i for i, sql in enumerate(ran) if sql.startswith("CREATE UNIQUE INDEX dr_latest_key ON #dr_latest"))
    assert ran[index].endswith("([id])")
    assert all("#dr_latest" not in sql or sql.startswith(("DROP TABLE IF EXISTS", "SELECT")) for sql in ran[:index])
    assert any(sql.startswith("INSERT INTO") for sql in ran[index:])
    assert not any("dr_staged_key" in sql for sql in ran)
    assert _sql(cfg, "SELECT name FROM {s}.users") == [("Ann",)]
    assert (result.records_inserted, result.records_skipped) == (1, 1)


def _stamp(cfg, rid=1):
    # As text, in UTC: pyodbc has no type for datetimeoffset, and ISO text sorts as its time does.
    return _sql(
        cfg,
        f"SELECT CONVERT(varchar(40), SWITCHOFFSET(_extracted_at, '+00:00'), 126) FROM {{s}}.users WHERE id = {rid}",
    )[0][0]


# What a bulk copy, or the JSON document rows once went as, could change on the way: each lands as it was.
_AWKWARD = [
    "",
    " ",
    "a ",
    'quo"te',
    "back\\slash",
    "\\u0041 as written",
    "line\nfeed\r\nand\ttab",
    "nul\x00inside",
    "\x01\x1f\x7f\x9f",
    "null",
    "[1,2]",
    '{"a": 1}',
    "é ü ñ 日本語",
    "😀 𝒳",
    "\u2028\u2029\ufeff\uffff",
    "x" * 4001,
    "é" * 9000,
    "😀" * 5000,
    "y" * 100_000,
]


def test_text_is_staged_exactly_as_given(cfg):
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text"})
    _load(cfg, [_rec({"id": i, "name": value}) for i, value in enumerate(_AWKWARD)], schema)
    stored = _sql(cfg, "SELECT id, CONVERT(varbinary(max), name) FROM {s}.users ORDER BY id")
    assert [(i, bytes(raw)) for i, raw in stored] == [(i, v.encode("utf-16-le")) for i, v in enumerate(_AWKWARD)]


def _counting_batches(dest, monkeypatch):
    # The rows of each Arrow batch a write hands the driver, one list per write_staging.
    writes = []
    batches = dest._batches

    def counted(*a):
        writes.append([])
        for batch, full in batches(*a):
            writes[-1].append(batch.num_rows)
            yield batch, full

    monkeypatch.setattr(dest, "_batches", counted)
    return writes


def test_a_copy_of_several_batches_keeps_its_rows_in_order(cfg, monkeypatch):
    # The newest row of a key is the one staged last, by the count each row carries: across
    # Arrow batches and across writes.
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 200)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 200)
    dest = _dest(cfg)
    writes = _counting_batches(dest, monkeypatch)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter(_rec({"id": i % 7, "name": f"first {i}"}) for i in range(50)))
        dest.write_staging(STAGING, iter(_rec({"id": i % 7, "name": f"second {i}"}) for i in range(50)))
        order = _sql(cfg, f"SELECT name, _dr_seq FROM {{s}}.{STAGING} ORDER BY _dr_seq")
        result = dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert all(len(batches) > 2 and sum(batches) == 50 for batches in writes) and len(writes) == 2
    assert order == [
        (f"{part} {i}", n) for n, (part, i) in enumerate(((p, i) for p in ("first", "second") for i in range(50)), 1)
    ]
    assert result.records_inserted == 7
    assert _users(cfg) == [(k, f"second {max(i for i in range(50) if i % 7 == k)}") for k in range(7)]


class _Dropping:
    # The bulk copy connection, whose copies fail as the driver says of a dropped connection:
    # `drops` is, for each copy in turn, None to let it through, "before" to drop it with nothing
    # sent, or "after" to drop it once SQL Server has committed its rows.
    def __init__(self, conn, drops, during=None):
        self._conn = conn
        self._drops = iter(drops)
        self._during = during or {}
        self.copies = 0

    def cursor(self):
        cur = self._conn.cursor()
        copy = cur.bulkcopy_arrow

        def dropping(*a, **kw):
            self.copies += 1
            self._during.get(self.copies, lambda: None)()
            drop = next(self._drops, None)
            if drop == "before":
                raise RuntimeError("IO error: Broken pipe (os error 32)")
            result = copy(*a, **kw)
            if drop == "after":
                raise RuntimeError("Connection closed: Connection closed by server while reading TDS packet header")
            return result

        cur.bulkcopy_arrow = dropping
        return cur

    def close(self):
        self._conn.close()


def _dropping(monkeypatch, drops, during=None):
    from ferryman.connectors.destinations import azure_sql

    opened = []
    open_bulk = azure_sql.open_bulk_connection
    monkeypatch.setattr(
        azure_sql,
        "open_bulk_connection",
        lambda *a: (opened.append(_Dropping(open_bulk(*a), drops, during)), opened[-1])[1],
    )
    return opened


def test_a_copy_whose_connection_dropped_is_sent_again_and_stages_each_row_once(cfg, monkeypatch):
    # A drop says nothing of whether the rows were committed: both ways, the batch lands once,
    # in its place among the others.
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 400)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 400)
    opened = _dropping(monkeypatch, [None, "before", "after", None, None, "after", "before"])
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        with patch.object(azure_sql, "log") as log:
            dest.write_staging(STAGING, iter(_rec({"id": i, "name": f"row {i}"}) for i in range(60)))
        assert _sql(cfg, f"SELECT id, name, _dr_seq FROM {{s}}.{STAGING} ORDER BY _dr_seq") == [
            (i, f"row {i}", i + 1) for i in range(60)
        ]
        dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert _users(cfg) == [(i, f"row {i}") for i in range(60)]
    assert log.warning.call_count == 4 and opened[0].copies > 8
    assert log.warning.call_args_list[0].args[1:] == (STAGING, 1, 3)


def test_a_copy_that_keeps_dropping_fails_its_write_and_stages_none_of_its_rows(cfg, monkeypatch):
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 400)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 400)
    opened = _dropping(monkeypatch, [None, None, "after", "before", "after"])
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1000, "name": "kept"})]))
        with pytest.raises(RuntimeError, match="^Connection closed"):
            dest.write_staging(STAGING, iter(_rec({"id": i, "name": f"row {i}"}) for i in range(60)))
        assert opened[0].copies == 5
        assert _sql(cfg, f"SELECT id, name, _dr_seq FROM {{s}}.{STAGING}") == [(1000, "kept", 1)]
        dest.write_staging(STAGING, iter([_rec({"id": 1001, "name": "next"})]))
        assert _sql(cfg, f"SELECT id, _dr_seq FROM {{s}}.{STAGING} ORDER BY _dr_seq") == [(1000, 1), (1001, 2)]
    finally:
        dest.close()


def test_an_error_that_is_not_a_dropped_connection_is_not_sent_again(cfg, monkeypatch):
    from ferryman.connectors.destinations import azure_sql

    opened = []
    open_bulk = azure_sql.open_bulk_connection

    class Timing(_Dropping):
        def cursor(self):
            cur = self._conn.cursor()

            def timed_out(*a, **kw):
                self.copies += 1
                raise RuntimeError("Timeout Error: Timeout expired")

            cur.bulkcopy_arrow = timed_out
            return cur

    monkeypatch.setattr(
        azure_sql, "open_bulk_connection", lambda *a: (opened.append(Timing(open_bulk(*a), [])), opened[-1])[1]
    )
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        with pytest.raises(RuntimeError, match="^Timeout Error"):
            dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "n"})]))
    finally:
        dest.close()
    assert opened[0].copies == 1


@pytest.mark.parametrize("second", [None, "after", "before"])
def test_a_canceled_write_starts_no_other_copy_and_sends_none_again(cfg, monkeypatch, second):
    # Cancel reaches only a statement: the copy under way ends as it will, and nothing follows it.
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 400)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 400)
    dest = _dest(cfg)
    opened = _dropping(monkeypatch, [None, second], during={2: dest.cancel})
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        with pytest.raises(RuntimeError, match="^The write was canceled$"):
            dest.write_staging(STAGING, iter(_rec({"id": i, "name": f"row {i}"}) for i in range(60)))
        assert opened[0].copies == 2
        assert _sql(cfg, f"SELECT COUNT(*) FROM {{s}}.{STAGING}") == [(0,)]
    finally:
        dest.close()


def test_a_small_write_is_one_bulk_copy_and_an_empty_one_is_none(cfg, monkeypatch):
    from ferryman.connectors.destinations import azure_sql

    opened = []
    open_bulk = azure_sql.open_bulk_connection

    class Counted:
        def __init__(self, conn):
            self._conn = conn
            self.copies = 0

        def cursor(self):
            cur = self._conn.cursor()
            copy = cur.bulkcopy_arrow

            def counted(*a, **kw):
                self.copies += 1
                return copy(*a, **kw)

            cur.bulkcopy_arrow = counted
            return cur

        def close(self):
            self._conn.close()

    monkeypatch.setattr(
        azure_sql, "open_bulk_connection", lambda *a: (opened.append(Counted(open_bulk(*a))), opened[-1])[1]
    )
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([]))
        assert opened == []
        dest.write_staging(STAGING, iter(_rec({"id": i, "name": "n"}) for i in range(5000)))
        dest.write_staging(STAGING, iter(_rec({"id": i, "name": "n"}) for i in range(5000, 5010)))
        assert _sql(cfg, f"SELECT COUNT(*), MAX(_dr_seq) FROM {{s}}.{STAGING}") == [(5010, 5010)]
    finally:
        dest.close()
    assert [bulk.copies for bulk in opened] == [2]


_TYPED = SourceSchema(
    stream="users",
    columns={
        "id": "integer",
        "name": "text",
        "code": "character varying(4000)",
        "amount": "numeric(12,2)",
        "seen": "timestamp with time zone",
        "ref": "uuid",
        "raw": "bytea",
        "doc": "jsonb",
    },
)


def test_staging_is_the_final_columns_type_where_a_bulk_copy_carries_it_and_text_elsewhere(cfg):
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", _TYPED, PK)
        staged = {c: info["type"] for c, info in dest._columns(cfg["schema"], STAGING).items()}
    finally:
        dest.close()
    assert staged == {
        "id": "int",
        "name": "nvarchar(max)",
        "code": "nvarchar(4000)",
        "amount": "decimal(12,2)",
        # A bulk copy stores every datetimeoffset at +00:00: text, which the merge converts.
        "seen": "nvarchar(4000)",
        "ref": "uniqueidentifier",
        "raw": "varbinary(max)",
        "doc": "nvarchar(max)",
        "_dr_extracted_at": "datetimeoffset(6)",
        "_dr_operation": "nvarchar(10)",
        "_dr_absent": "nvarchar(max)",
        "_dr_seq": "bigint",
    }


def test_a_bounded_staging_column_holds_all_its_final_column_can(cfg):
    # 4,000 UTF-16 units: 2,000 characters outside the BMP.
    full = ["x" * 4000, "😀" * 2000, "é" * 4000]
    _load(cfg, [_rec({"id": i, "code": v}) for i, v in enumerate(full)], _TYPED)
    stored = _sql(cfg, "SELECT id, CONVERT(varbinary(max), code) FROM {s}.users ORDER BY id")
    assert [bytes(raw) for _, raw in stored] == [v.encode("utf-16-le") for v in full]


@pytest.mark.parametrize("value", ["x" * 4000, "x" * 3999 + " ", "x" * 3990 + " " * 10, "\U0001f600" * 2000])
def test_a_value_that_fills_its_bounded_staging_column_is_still_measured_against_a_shorter_final_one(cfg, value):
    # The length check marks the value's end before it counts, and a bounded column's
    # concatenation would cut the mark off: the value then passed, and CONVERT cut it.
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "character varying(3999)"})
    _load(cfg, [_rec({"id": 1, "name": "y" * 3999})], schema)
    with pytest.raises(PipelineConfigError) as refused:
        _load(cfg, [_rec({"id": 2, "name": value})], schema)
    assert str(refused.value) == "A value of column name is longer than the destination column's 3999 characters."
    assert _sql(cfg, "SELECT id, LEN(name) FROM {s}.users") == [(1, 3999)]


def test_a_record_with_a_column_staging_lacks_still_says_which_of_its_own_it_left_out(cfg):
    # Counted by size, a record of as many fields as staging has columns passed for complete,
    # and a change's omitted column was then written as NULL.
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(
            STAGING, iter([_rec({"id": 1, "added_mid_run": "x"}), _rec({"id": 2, "name": "n", "added_mid_run": "x"})])
        )
        assert _sql(cfg, f"SELECT id, name, _dr_absent FROM {{s}}.{STAGING} ORDER BY _dr_seq") == [
            (1, None, '["name"]'),
            (2, "n", None),
        ]
    finally:
        dest.close()


def test_a_batch_ends_by_its_rows_too_when_their_values_are_empty(cfg, monkeypatch):
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 2000)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 2000)
    dest = _dest(cfg)
    writes = _counting_batches(dest, monkeypatch)
    try:
        dest.prepare_staging_table(STAGING, "users", _TYPED, PK)
        dest.write_staging(STAGING, iter(_rec({"id": i}) for i in range(200)))
        assert _sql(cfg, f"SELECT COUNT(*), MIN(_dr_absent) FROM {{s}}.{STAGING}") == [
            (200, json.dumps([c for c in _TYPED.columns if c != "id"]))
        ]
    finally:
        dest.close()
    assert len(writes[0]) > 5 and sum(writes[0]) == 200


@pytest.mark.parametrize(
    "column, value, said",
    [
        ("code", "x" * 4001, "A value of column code is longer than the destination column's 4000 characters."),
        ("code", "😀" * 2001, "A value of column code is longer than the destination column's 4000 characters."),
        ("amount", "1" * 4001, "A value of column amount doesn't fit the destination column's type, decimal(12,2)."),
        ("ref", "SECRET" * 1000, "A value of column ref doesn't fit the destination column's type, uniqueidentifier."),
    ],
)
def test_a_value_past_a_bounded_staging_column_is_refused_by_column_never_by_value(cfg, column, value, said):
    # The driver would refuse it too, as its own error, retried: refused first, in the words the
    # merge has for a value its final column can't take.
    with pytest.raises(PipelineConfigError) as refused:
        _load(cfg, [_rec({"id": 1, column: "1"}), _rec({"id": 2, column: value})], _TYPED)
    assert str(refused.value) == said
    assert refused.value.__context__ is None or refused.value.__suppress_context__


def test_a_write_by_a_connection_that_did_not_prepare_the_table_bounds_its_columns_the_same(cfg):
    first = _dest(cfg)
    second = _dest(cfg)
    try:
        first.prepare_staging_table(STAGING, "users", _TYPED, PK)
        first.close()
        second.write_staging(STAGING, iter([_rec({"id": 1, "name": "y" * 9000, "code": "ok"})]))
        assert _sql(cfg, f"SELECT id, LEN(name), code, _dr_seq FROM {{s}}.{STAGING}") == [(1, 9000, "ok", 1)]
        with pytest.raises(PipelineConfigError, match="^A value of column code is longer than the destination"):
            second.write_staging(STAGING, iter([_rec({"id": 2, "code": "x" * 4001})]))
    finally:
        second.close()


def test_a_failed_copy_stages_none_of_its_rows(cfg, monkeypatch):
    # The refused value is in a batch the driver asks for after it has sent others.
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 20)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 20)
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", _TYPED, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1, "code": "kept"})]))
        writes = _counting_batches(dest, monkeypatch)
        gone = [_rec({"id": i, "code": "gone"}) for i in range(2, 40)]
        with pytest.raises(PipelineConfigError) as refused:
            dest.write_staging(STAGING, iter([*gone, _rec({"id": 40, "code": "x" * 4001})]))
        assert str(refused.value) == "A value of column code is longer than the destination column's 4000 characters."
        # Every row is a batch here; the last one before the refused value was still held back.
        assert refused.value.__suppress_context__ and len(writes[0]) == 37
        assert _sql(cfg, f"SELECT id, code, _dr_seq FROM {{s}}.{STAGING}") == [(1, "kept", 1)]
        # And the next write counts on from the rows that are there.
        dest.write_staging(STAGING, iter([_rec({"id": 2, "code": "next"})]))
        assert _sql(cfg, f"SELECT id, _dr_seq FROM {{s}}.{STAGING} ORDER BY _dr_seq") == [(1, 1), (2, 2)]
    finally:
        dest.close()


_EXACT = SourceSchema(
    stream="users",
    columns={
        "id": "integer",
        "small": "smallint",
        "big": "bigint",
        "amount": "numeric(12,2)",
        "ratio": "double precision",
        "approx": "real",
        "flag": "boolean",
        "day": "date",
        "at": "timestamp without time zone",
        "clock": "time without time zone",
        "ref": "uuid",
        "raw": "bytea",
        "code": "character varying(10)",
    },
)
_EXACT_TYPES = {
    "id": "int",
    "small": "smallint",
    "big": "bigint",
    "amount": "decimal(12,2)",
    "ratio": "float",
    "approx": "real",
    "flag": "bit",
    "day": "date",
    "at": "datetime2(6)",
    "clock": "time(6)",
    "ref": "uniqueidentifier",
    "raw": "varbinary(max)",
    "code": "nvarchar(10)",
}


@pytest.mark.parametrize(
    "column, value",
    [
        ("small", 1 << 15),
        ("small", "40000"),
        ("big", 1 << 63),
        ("big", "9223372036854775808"),
        ("big", "1.0"),
        ("big", 1.5),
        ("big", ""),
        ("big", " 7"),
        ("amount", Decimal("12345678901.00")),
        ("amount", "99999999999.995"),
        ("amount", "1e3"),
        ("amount", Decimal("NaN")),
        ("amount", float("inf")),
        ("amount", "SECRET"),
        ("ratio", float("nan")),
        ("ratio", float("-inf")),
        ("ratio", "SECRET"),
        ("approx", 1e39),
        ("approx", 3.4028236e38),
        ("flag", "maybe"),
        ("day", "02/29/2024"),
        ("day", "2023-02-29"),
        ("at", "2024-13-01 00:00:00"),
        ("at", "yesterday"),
        ("clock", "24:00:00"),
        ("clock", "noon"),
        ("ref", "0123456789abcdef0123456789abcdef"),
        ("ref", "SECRET"),
        ("raw", "0102"),
        ("raw", "0x012"),
    ],
)
def test_a_value_that_is_none_of_its_columns_type_is_refused_as_it_is_staged(cfg, column, value):
    # By the write to staging, never left for the merge to find, and by column: no message carries
    # the value, and none of the write's rows stay.
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", _EXACT, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1})]))
        with pytest.raises(PipelineConfigError) as refused:
            dest.write_staging(STAGING, iter([_rec({"id": 2}), _rec({"id": 3, column: value})]))
        assert _sql(cfg, f"SELECT id FROM {{s}}.{STAGING}") == [(1,)]
    finally:
        dest.close()
    assert str(refused.value) == (
        f"A value of column {column} doesn't fit the destination column's type, {_EXACT_TYPES[column]}."
    )
    assert refused.value.__context__ is None or refused.value.__suppress_context__


def test_a_binary_value_longer_than_its_column_is_refused_as_it_is_staged(cfg):
    schema = SourceSchema(stream="users", columns={"id": "bytea", "name": "text"})
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
        dest.write_staging(STAGING, iter([_rec({"id": b"x" * 900})]))
        with pytest.raises(PipelineConfigError) as refused:
            dest.write_staging(STAGING, iter([_rec({"id": b"x" * 901})]))
    finally:
        dest.close()
    assert str(refused.value) == "A value of column id is longer than the destination column's 900 bytes."


def _as_real(value):
    import struct

    return struct.unpack("f", struct.pack("f", value))[0]


_OFFSET = timezone(timedelta(hours=2))


@pytest.mark.parametrize(
    "column, value, lands, as_convert",
    [
        ("small", "-32768", -32768, True),
        ("big", Decimal("7"), 7, True),
        ("big", "+9223372036854775807", (1 << 63) - 1, True),
        ("big", True, 1, True),
        ("amount", "1.005", Decimal("1.01"), True),
        ("amount", "-1.005", Decimal("-1.01"), True),
        ("amount", Decimal("0.004"), Decimal("0.00"), True),
        ("amount", 1.005, Decimal("1.01"), True),
        ("amount", Decimal("1E+3"), Decimal("1000.00"), True),
        # CONVERT read no exponent into a decimal: a float's own text for a large or a small one.
        ("amount", 1e-7, Decimal("0.00"), False),
        ("ratio", "1e-3", 0.001, True),
        ("ratio", 7, 7.0, True),
        ("ratio", 0.1 + 0.2, 0.1 + 0.2, True),
        ("ratio", 1.7976931348623157e308, 1.7976931348623157e308, True),
        # CONVERT made this text 0: the float is now stored as it is.
        ("ratio", 5e-324, 5e-324, False),
        ("approx", 0.1, _as_real(0.1), True),
        ("approx", "3.4028235e38", _as_real(3.4028235e38), True),
        ("flag", "true", True, True),
        ("flag", 0, False, True),
        ("flag", 2, True, True),
        ("day", "2024-02-29", date(2024, 2, 29), True),
        ("day", datetime(2024, 2, 29, 23, 59), date(2024, 2, 29), True),
        ("at", "2024-02-29 10:00:00.1234567", datetime(2024, 2, 29, 10, 0, 0, 123456), False),
        ("at", "2024-02-29T10:00:00", datetime(2024, 2, 29, 10), True),
        ("at", date(2024, 2, 29), datetime(2024, 2, 29), True),
        # On its own clock, as CONVERT reads a text with an offset into a datetime2.
        ("at", datetime(2024, 2, 29, 10, 0, 0, 5, tzinfo=_OFFSET), datetime(2024, 2, 29, 10, 0, 0, 5), True),
        ("clock", "10:00", time(10, 0), True),
        ("clock", time(1, 2, 3, 456789), time(1, 2, 3, 456789), True),
        ("ref", uuid.UUID("0123abcd-4567-89ab-cdef-0123456789ab"), "0123ABCD-4567-89AB-CDEF-0123456789AB", True),
        ("ref", "0123ABCD-4567-89ab-cdef-0123456789ab", "0123ABCD-4567-89AB-CDEF-0123456789AB", True),
        ("raw", "0x0102", b"\x01\x02", True),
        ("raw", bytearray(b"\x00\xff"), b"\x00\xff", True),
        ("raw", b"", b"", True),
        ("code", "😀" * 5, "😀" * 5, True),
    ],
)
def test_a_value_of_its_columns_type_lands_as_that_value_however_it_was_carried(cfg, column, value, lands, as_convert):
    # `as_convert`: and as SQL Server's own CONVERT made the text staging once held in its place,
    # so a table loaded then is read as unchanged now.
    from ferryman.connectors.destinations.azure_sql import _style

    _load(cfg, [_rec({"id": 1, column: value})], _EXACT)
    (landed,) = _sql(cfg, f"SELECT [{column}] FROM {{s}}.users")[0]
    if isinstance(landed, (bytes, bytearray)):
        landed = bytes(landed)
    assert landed == lands and type(landed) is type(lands)
    if as_convert:
        kind = _EXACT_TYPES[column]
        (converted,) = _sql(cfg, f"SELECT CONVERT({kind}, ?{_style(kind)})", _text(value))[0]
        assert converted == landed
    result, _ = _load(cfg, [_rec({"id": 1, column: value})], _EXACT)
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (0, 0, 1)


def test_a_value_staged_as_text_beside_typed_ones_is_still_refused_by_column_in_the_merge(cfg):
    # A datetimeoffset stays text in staging; the merge that reads staging itself names its column.
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", _TYPED, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1, "seen": "SECRET"})]))
        with pytest.raises(PipelineConfigError) as refused:
            dest.merge_to_final(STAGING, "users", PK, WriteMode.MERGE, DeleteStrategy.IGNORE)
    finally:
        dest.close()
    assert str(refused.value) == "A value of column seen doesn't fit the destination column's type, datetimeoffset(6)."
    assert refused.value.__suppress_context__
    assert _sql(cfg, "SELECT COUNT(*) FROM {s}.users") == [(0,)]


def test_a_bulk_copy_signs_in_with_a_password_and_a_schema_that_need_quoting(mssql_config):
    # The copy's connection is made from the same settings by another parser (mssql-python's,
    # then its bulk copy's own): neither may read a password's or a name's tail as its own words.
    password = "Aa1!p;Encrypt=no}x{=y"
    login = f"l_{uuid.uuid4().hex[:12]}"
    schema = f"odd ]. {uuid.uuid4().hex[:8]}"
    quoted = schema.replace("]", "]]")
    admin = _connect(mssql_config)
    admin.cursor().execute(
        f"CREATE LOGIN {login} WITH PASSWORD = '{password}', CHECK_POLICY = OFF; "
        f"CREATE USER {login} FOR LOGIN {login}; ALTER ROLE db_owner ADD MEMBER {login}"
    )
    admin.cursor().execute(f"CREATE SCHEMA [{quoted}]")
    admin.close()
    cfg = {**mssql_config, "user": login, "password": password, "schema": schema}
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    assert _sql({**mssql_config, "schema": "dbo"}, f"SELECT id, name FROM [{quoted}].users") == [(1, "Ada")]


def _seeking(ran):
    # The statements that looked the staged keys up through the final table's index, by their verb.
    return [sql.split(" ", 1)[0] for sql in ran if "WITH (FORCESEEK)" in sql]


def _fifty():
    return [_rec({"id": i, "name": f"n{i}"}) for i in range(1, 51)]


def test_a_merge_of_few_rows_into_many_looks_them_up_by_the_key(cfg, monkeypatch):
    # Left to choose, SQL Server read the whole final table for the update and again for the
    # insert, copying every row aside for the second: 200,000 rows into 10,000,000 spent 26 of 33
    # seconds on it. While the stage is at most half of the table's rows, both statements go
    # through the key's index.
    _load(cfg, _fifty())
    ran = _recorded(monkeypatch)
    result, _ = _load(cfg, [_rec({"id": 50, "name": "changed"}), _rec({"id": 51, "name": "new"})])
    assert _seeking(ran) == ["UPDATE", "INSERT"]
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 1, 0)
    assert _users(cfg)[-2:] == [(50, "changed"), (51, "new")] and len(_users(cfg)) == 51

    # Twenty-five rows are under half of 51 and twenty-six are over.
    ran.clear()
    _load(cfg, [_rec({"id": i, "name": "under"}) for i in range(1, 26)])
    assert _seeking(ran) == ["UPDATE", "INSERT"]
    ran.clear()
    result, _ = _load(cfg, [_rec({"id": i, "name": "over"}) for i in range(1, 27)])
    assert _seeking(ran) == []
    assert (result.records_updated, len(_users(cfg))) == (26, 51)


def test_a_first_load_and_a_replace_look_nothing_up(cfg, monkeypatch):
    ran = _recorded(monkeypatch)
    _load(cfg, _fifty())
    _load(cfg, [_rec({"id": 1, "name": "only"})], write_mode=WriteMode.REPLACE)
    assert _seeking(ran) == []
    assert _users(cfg) == [(1, "only")]


def test_the_lookup_goes_through_a_key_of_several_columns_staged_as_text(cfg, monkeypatch):
    # A varchar key column is staged as text and converted into #dr_latest; the table is keyed by
    # a unique index of Ferryman's own, on a heap, since it was made without a primary key.
    schema = SourceSchema(stream="users", columns={"code": "character varying(20)", "id": "integer", "name": "text"})
    pk = ["code", "id"]
    _sql(cfg, "CREATE TABLE {s}.users (code varchar(20) NOT NULL, id int NOT NULL, name nvarchar(max))")
    _load(cfg, [_rec({"code": f"c{i % 5}", "id": i, "name": f"n{i}"}) for i in range(50)], schema=schema, pk=pk)
    ran = _recorded(monkeypatch)
    result, _ = _load(
        cfg,
        [_rec({"code": "c4", "id": 49, "name": "changed"}), _rec({"code": "c0", "id": 49, "name": "new"})],
        schema=schema,
        pk=pk,
    )
    assert _seeking(ran) == ["UPDATE", "INSERT"]
    assert (result.records_inserted, result.records_updated) == (1, 1)
    assert _sql(cfg, "SELECT code, name FROM {s}.users WHERE id = 49 ORDER BY code") == [
        ("c0", "new"),
        ("c4", "changed"),
    ]


@pytest.mark.parametrize(
    "delete, verbs, left",
    [
        (DeleteStrategy.HARD_DELETE, ["DELETE", "UPDATE", "INSERT"], 50),
        (DeleteStrategy.SOFT_DELETE, ["UPDATE", "UPDATE", "INSERT"], 50),
        (DeleteStrategy.IGNORE, ["UPDATE", "INSERT"], 51),
    ],
)
def test_a_change_batch_of_few_rows_into_many_looks_them_up_by_the_key(cfg, monkeypatch, delete, verbs, left):
    _load(cfg, _fifty())
    ran = _recorded(monkeypatch)
    result = _apply(
        cfg,
        [
            _rec({"id": 50, "name": "changed"}, Operation.UPDATE),
            _rec({"id": 51, "name": "new"}, Operation.INSERT),
            _rec({"id": 49}, Operation.DELETE),
        ],
        delete=delete,
    )
    assert _seeking(ran) == verbs
    assert (result.records_inserted, result.records_updated) == (1, 1)
    live = _sql(cfg, "SELECT id, name FROM {s}.users WHERE _deleted_at IS NULL AND id >= 49 ORDER BY id")
    assert live[-2:] == [(50, "changed"), (51, "new")]
    assert _sql(cfg, "SELECT COUNT(*) FROM {s}.users WHERE _deleted_at IS NULL") == [(left,)]


def test_a_change_batch_that_truncates_looks_nothing_up(cfg, monkeypatch):
    _load(cfg, _fifty())
    ran = _recorded(monkeypatch)
    _apply(cfg, [_rec({}, Operation.TRUNCATE), _rec({"id": 60, "name": "after"}, Operation.INSERT)])
    assert _seeking(ran) == []
    assert _users(cfg) == [(60, "after")]


def _writes(ran, cfg):
    # The statements that write the final table, each with whether it locks the whole of it.
    final = f"[{cfg['schema']}].[users]"
    verbs = ("UPDATE f ", f"INSERT INTO {final}", "DELETE f ")
    return [(sql.split(" ", 1)[0], "TABLOCK" in sql) for sql in ran if sql.startswith(verbs)]


def _table_locks(cfg, monkeypatch):
    # The locks on the final table each time its write commits, seen from another session.
    held = []

    def modes(table):
        found = _sql(
            cfg,
            "SELECT request_mode FROM sys.dm_tran_locks WHERE resource_type = 'OBJECT' "
            "AND resource_database_id = DB_ID() AND resource_associated_entity_id = ?",
            table,
        )
        return sorted(mode for (mode,) in found)

    class Watched:
        def __init__(self, conn, table):
            self._conn = conn
            self._table = table

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def commit(self):
            held.append(modes(self._table))
            return self._conn.commit()

    def seen(write):
        def writing(self, *args, **kwargs):
            conn = self._conn
            # Read before the write: OBJECT_ID waits for a truncate's lock on the table's schema.
            ((table,),) = _sql(cfg, "SELECT OBJECT_ID('{s}.users')")
            self._conn = Watched(conn, table)
            try:
                return write(self, *args, **kwargs)
            finally:
                self._conn = conn

        return writing

    monkeypatch.setattr(AzureSqlDestination, "merge_to_final", seen(AzureSqlDestination.merge_to_final))
    monkeypatch.setattr(AzureSqlDestination, "apply_changes", seen(AzureSqlDestination.apply_changes))
    return held


def test_a_write_locks_rows_unless_its_pipeline_chose_the_table(cfg, monkeypatch):
    ran = _recorded(monkeypatch)
    held = _table_locks(cfg, monkeypatch)
    _load(cfg, _fifty())
    _load(cfg, [_rec({"id": 50, "name": "changed"}), _rec({"id": 51, "name": "new"})])
    assert not any(locked for _, locked in _writes(ran, cfg))
    assert held[-1] == ["IX"]


@pytest.mark.parametrize(
    "write_mode, delete, verbs",
    [
        (WriteMode.MERGE, DeleteStrategy.IGNORE, ["UPDATE", "INSERT"]),
        (WriteMode.MERGE, DeleteStrategy.HARD_DELETE, ["UPDATE", "INSERT", "DELETE"]),
        (WriteMode.MERGE, DeleteStrategy.SOFT_DELETE, ["UPDATE", "INSERT", "UPDATE"]),
        (WriteMode.APPEND, DeleteStrategy.IGNORE, ["INSERT"]),
        (WriteMode.REPLACE, DeleteStrategy.IGNORE, ["INSERT"]),
    ],
)
def test_a_pipeline_that_locks_the_table_locks_it_in_every_statement_of_a_merge(
    cfg, monkeypatch, write_mode, delete, verbs
):
    _load(cfg, _fifty())
    made_with(
        monkeypatch, AzureSqlDestination, curated_columns=frozenset({"_deleted_at"}), target_options={"lock": "table"}
    )
    ran = _recorded(monkeypatch)
    held = _table_locks(cfg, monkeypatch)
    rows = [_rec({"id": 50, "name": "changed"}), _rec({"id": 51, "name": "new"})]
    result, _ = _load(cfg, rows, write_mode=write_mode, delete=delete)
    assert _writes(ran, cfg) == [(verb, True) for verb in verbs]
    # One lock on the whole table, held to the commit, and the lookup by the key kept with it. A
    # replace's truncate already holds the table's schema, which is all SQL Server then lists.
    assert ("Sch-M" if write_mode == WriteMode.REPLACE else "X") in held[-1]
    if write_mode == WriteMode.MERGE:
        assert "WITH (FORCESEEK, TABLOCK)" in next(sql for sql in ran if sql.startswith("UPDATE f "))
        assert (result.records_inserted, result.records_updated) == (1, 1)
    live = _sql(cfg, "SELECT id, name FROM {s}.users WHERE _deleted_at IS NULL ORDER BY id")
    # An append inserts only the key the table lacks.
    assert live[-2:] == [(50, "n50" if write_mode == WriteMode.APPEND else "changed"), (51, "new")]


@pytest.mark.parametrize(
    "delete, verbs",
    [
        (DeleteStrategy.HARD_DELETE, ["DELETE", "UPDATE", "INSERT"]),
        (DeleteStrategy.SOFT_DELETE, ["UPDATE", "UPDATE", "INSERT"]),
        (DeleteStrategy.IGNORE, ["UPDATE", "INSERT"]),
    ],
)
def test_a_pipeline_that_locks_the_table_locks_it_in_every_statement_of_a_change_batch(cfg, monkeypatch, delete, verbs):
    _load(cfg, _fifty())
    made_with(
        monkeypatch, AzureSqlDestination, curated_columns=frozenset({"_deleted_at"}), target_options={"lock": "table"}
    )
    ran = _recorded(monkeypatch)
    held = _table_locks(cfg, monkeypatch)
    result = _apply(
        cfg,
        [
            _rec({"id": 50, "name": "changed"}, Operation.UPDATE),
            _rec({"id": 51, "name": "new"}, Operation.INSERT),
            _rec({"id": 49}, Operation.DELETE),
        ],
        delete=delete,
    )
    assert _writes(ran, cfg) == [(verb, True) for verb in verbs]
    assert "X" in held[-1]
    assert (result.records_inserted, result.records_updated) == (1, 1)
    live = _sql(cfg, "SELECT id, name FROM {s}.users WHERE _deleted_at IS NULL AND id >= 49 ORDER BY id")
    assert live[-2:] == [(50, "changed"), (51, "new")]


def test_merge_writes_nothing_for_a_row_read_again_unchanged(cfg):
    # A run reads at its watermark again, so its last row comes back every time: it was
    # rewritten, and counted updated, whether or not anything in it had changed.
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    first = _stamp(cfg)
    result, _ = _load(
        cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bob"}), _rec({"id": 3, "name": "Cy"})]
    )
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 1, 1)
    assert _stamp(cfg) == first and _stamp(cfg, 2) > first


@pytest.mark.parametrize(
    "first, second, changed",
    [
        ("Ada", None, True),
        (None, "Ada", True),
        (None, None, False),
        # The database's default collation compares these as equal, and = ignores trailing spaces.
        ("Ada", "ada", True),
        ("Ada", "Ada ", True),
    ],
)
def test_merge_tells_a_changed_value_from_the_same_one(cfg, first, second, changed):
    _load(cfg, [_rec({"id": 1, "name": first})])
    result, _ = _load(cfg, [_rec({"id": 1, "name": second})])
    assert result.records_updated == int(changed)
    assert _sql(cfg, "SELECT name, DATALENGTH(name) FROM {s}.users") == [
        (second, None if second is None else 2 * len(second)),
    ]
    assert _sql(cfg, "SELECT CONVERT(varbinary(max), name) FROM {s}.users") == [
        (None if second is None else second.encode("utf-16-le"),),
    ]


def test_a_change_of_only_a_times_offset_is_written(cfg):
    # One instant, equal to SQL Server's =, and another stored value.
    schema = SourceSchema(stream="users", columns={"id": "integer", "at": "timestamp with time zone"})
    utc = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
    plus_one = utc.astimezone(timezone(timedelta(hours=1)))
    _load(cfg, [_rec({"id": 1, "at": utc})], schema=schema)
    same, _ = _load(cfg, [_rec({"id": 1, "at": utc})], schema=schema)
    moved, _ = _load(cfg, [_rec({"id": 1, "at": plus_one})], schema=schema)
    assert (same.records_updated, moved.records_updated) == (0, 1)
    assert _sql(cfg, "SELECT DATEPART(tz, at) FROM {s}.users") == [(60,)]


def test_a_row_marked_deleted_that_comes_back_unchanged_is_live_again(cfg):
    soft = DeleteStrategy.SOFT_DELETE
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})], delete=soft)
    result, _ = _load(cfg, [_rec({"id": 1, "name": "Ada"})], delete=soft)
    assert (result.records_updated, result.records_deleted) == (0, 1)
    result, _ = _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})], delete=soft)
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (0, 1, 0)
    assert _sql(cfg, "SELECT COUNT(*) FROM {s}.users WHERE _deleted_at IS NOT NULL") == [(0,)]


def test_append_never_rewrites_a_row(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"})], write_mode=WriteMode.APPEND)
    result, _ = _load(cfg, [_rec({"id": 1, "name": "X"}), _rec({"id": 2, "name": "Bo"})], write_mode=WriteMode.APPEND)
    assert _users(cfg) == [(1, "Ada"), (2, "Bo")]
    assert (result.records_inserted, result.records_updated, result.records_skipped) == (1, 0, 1)


def test_replace_overwrites_and_counts_what_it_removed(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result, _ = _load(cfg, [_rec({"id": 3, "name": "Cy"})], write_mode=WriteMode.REPLACE)
    assert _users(cfg) == [(3, "Cy")]
    assert result.records_deleted == 2


def test_hard_delete_removes_and_soft_delete_marks_absent_keys(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})])
    result, _ = _load(cfg, [_rec({"id": 1, "name": "Ada"})], delete=DeleteStrategy.SOFT_DELETE)
    assert result.records_deleted == 1
    assert sorted(_sql(cfg, "SELECT id, CASE WHEN _deleted_at IS NULL THEN 0 ELSE 1 END FROM {s}.users")) == [
        (1, 0),
        (2, 1),
    ]
    # Back in the snapshot, it is live again.
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"})], delete=DeleteStrategy.SOFT_DELETE)
    assert _sql(cfg, "SELECT COUNT(*) FROM {s}.users WHERE _deleted_at IS NOT NULL") == [(0,)]
    _load(cfg, [_rec({"id": 2, "name": "Bo"})], delete=DeleteStrategy.HARD_DELETE)
    assert _users(cfg) == [(2, "Bo")]


def test_an_empty_snapshot_never_empties_the_table(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    with pytest.raises(RuntimeError, match="refusing to remove the 1 rows"):
        _load(cfg, [], write_mode=WriteMode.REPLACE)
    assert _users(cfg) == [(1, "Ada")]


def test_text_keys_differing_only_in_case_are_two_rows(cfg):
    # The database's default collation compares 'abc' and 'ABC' as one key.
    schema = SourceSchema(stream="users", columns={"id": "text", "name": "text"})
    _load(cfg, [_rec({"id": "abc", "name": "lower"}), _rec({"id": "ABC", "name": "upper"})], schema=schema)
    _load(cfg, [_rec({"id": "abc", "name": "lower2"})], schema=schema)
    assert sorted(_sql(cfg, "SELECT id, name FROM {s}.users")) == [("ABC", "upper"), ("abc", "lower2")]
    assert _type(cfg, "users", "id") == "nvarchar(450)"


def test_every_kind_of_value_lands_as_its_type(cfg):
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
        },
    )
    ref = uuid.uuid4()
    _load(
        cfg,
        [
            _rec(
                {
                    "id": 1,
                    "price": Decimal("12.34"),
                    "ratio": 0.5,
                    "ok": True,
                    "day": date(2026, 1, 2),
                    "at": datetime(2026, 1, 2, 3, 4, 5, 123456),
                    "at_tz": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                    "clock": time(3, 4, 5),
                    "ref": ref,
                    "raw": b"\x00\xff",
                    "tags": ["a", "b"],
                    "doc": JsonText('{"n": 1.10}'),
                    "big": Decimal("12345678901234567890.5"),
                }
            )
        ],
        schema=schema,
    )
    (row,) = _sql(
        cfg,
        "SELECT price, ratio, ok, day, at, clock, CAST(ref AS nvarchar(36)), raw, tags, doc, big, "
        "CONVERT(nvarchar(40), at_tz, 127) FROM {s}.users",
    )
    assert row[:6] == (
        Decimal("12.34"),
        0.5,
        True,
        date(2026, 1, 2),
        datetime(2026, 1, 2, 3, 4, 5, 123456),
        time(3, 4, 5),
    )
    assert row[6].lower() == str(ref)
    assert row[7] == b"\x00\xff"
    assert json.loads(row[8]) == ["a", "b"]
    assert row[9] == '{"n": 1.10}'
    assert row[10] == Decimal("12345678901234567890.5")
    assert row[11].startswith("2026-01-02T03:04:05")


def test_bytes_inside_a_list_land_as_their_hex_and_match_on_the_next_run(cfg):
    # psycopg2 hands a bytea[] over as a list of memoryviews, which went into the JSON as their
    # addresses in memory ("<memory at 0x7f…>"): no bytes kept, and another text on every run.
    schema = SourceSchema(stream="users", columns={"id": "integer", "blobs": "bytea[]"})
    first, _ = _load(cfg, [_rec({"id": 1, "blobs": [memoryview(b"\x00\xff"), None, b""]})], schema=schema)
    again, _ = _load(cfg, [_rec({"id": 1, "blobs": [memoryview(b"\x00\xff"), None, b""]})], schema=schema)

    assert _sql(cfg, "SELECT blobs FROM {s}.users") == [('["0x00ff", null, "0x"]',)]
    assert (first.records_inserted, again.records_inserted, again.records_updated) == (1, 0, 0)


def test_a_value_that_does_not_fit_names_its_column_never_the_value(cfg):
    schema = SourceSchema(stream="users", columns={"id": "integer", "n": "integer"})
    with pytest.raises(PipelineConfigError) as exc:
        _load(cfg, [_rec({"id": 1, "n": "s3cret-not-a-number"})], schema=schema)
    assert "column n" in str(exc.value)
    assert "s3cret" not in str(exc.value)


def test_a_key_longer_than_the_column_is_refused_rather_than_cut(cfg):
    # CONVERT would cut it to 450 characters, and two such keys would be one.
    schema = SourceSchema(stream="users", columns={"id": "text", "name": "text"})
    with pytest.raises(PipelineConfigError, match="column id is longer than the destination column's 450 characters"):
        _load(cfg, [_rec({"id": "k" * 451, "name": "x"})], schema=schema)


def test_a_composite_key_past_the_index_limit_is_a_config_error(cfg):
    # 300 + 300 characters is 1200 bytes, past the 900 a clustered primary key takes.
    schema = SourceSchema(stream="users", columns={"a": "text", "b": "text", "v": "integer"})
    _load(cfg, [_rec({"a": "x" * 200, "b": "y" * 200, "v": 1})], schema=schema, pk=["a", "b"])
    with pytest.raises(PipelineConfigError, match="primary key is longer than SQL Server's index"):
        _load(cfg, [_rec({"a": "x" * 300, "b": "y" * 300, "v": 2})], schema=schema, pk=["a", "b"])
    assert _sql(cfg, "SELECT v FROM {s}.users") == [(1,)]


def test_the_staging_table_is_held_by_one_run_at_a_time(cfg):
    first = _dest(cfg)
    try:
        first.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        second = _dest(cfg)
        try:
            with pytest.raises(RuntimeError, match="held by another run"):
                second.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        finally:
            second.close()
    finally:
        first.close()
    # Released on close: the next run takes it.
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])


def test_stale_staging_tables_are_dropped_unless_active_or_held(cfg):
    dest = _dest(cfg)
    try:
        for name in ("_dr_staging_aaaa", "_dr_staging_bbbb", "_dr_staging_cccc"):
            dest.prepare_staging_table(name, "users", SCHEMA, PK)
    finally:
        dest.close()
    holder = _dest(cfg)
    try:
        holder.prepare_staging_table("_dr_staging_cccc", "users", SCHEMA, PK)
        sweeper = _dest(cfg)
        try:
            assert sweeper.cleanup_stale_staging_tables(["bbbb"]) == 1
        finally:
            sweeper.close()
    finally:
        holder.close()
    names = {n for (n,) in _sql(cfg, "SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('{s}')")}
    assert {"_dr_staging_bbbb", "_dr_staging_cccc"} <= names and "_dr_staging_aaaa" not in names


def test_namespaces_are_listed_and_created(cfg):
    dest = _dest(cfg)
    try:
        assert cfg["schema"] in dest.list_namespaces()
        dest.create_namespace(f"{cfg['schema']}_new")
        dest.create_namespace(f"{cfg['schema']}_new")  # already there: no error
        assert f"{cfg['schema']}_new" in dest.list_namespaces()
    finally:
        dest.close()


def test_drops(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    dest = _dest(cfg)
    try:
        dest.drop_staging_table(STAGING)
        dest.drop_final_table("users")
    finally:
        dest.close()
    assert _sql(cfg, "SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('{s}')") == []


# CDC --------------------------------------------------------------------------------------


def test_drop_final_table_gives_up_on_a_lock_instead_of_hanging(cfg):
    # As on Postgres (#331): deleting a pipeline with its table waited without limit behind a
    # session with the table open in a transaction.
    import time

    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    dest = _dest(cfg)
    writer = _connect(cfg)
    writer.autocommit = False
    try:
        writer.cursor().execute(f"SELECT COUNT(*) FROM {cfg['schema']}.users WITH (TABLOCKX, HOLDLOCK)")
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="another session is using the table"):
            dest.drop_final_table("users")
        assert time.monotonic() - started < 15
        writer.rollback()
        assert _users(cfg) == [(1, "Ada")]
        dest.drop_final_table("users")
        assert _sql(cfg, "SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID('{s}') AND name = 'users'") == []
    finally:
        writer.close()
        dest.close()


def _apply(cfg, records, delete=DeleteStrategy.HARD_DELETE, full_snapshot=False, schema=SCHEMA):
    dest = _dest(cfg)
    try:
        changes = dest.prepare_staging_table(STAGING, "users", schema, PK)
        dest.write_staging(STAGING, iter(records))
        return dest.apply_changes(STAGING, "users", PK, delete, full_snapshot=full_snapshot, refill=changes.refill)
    finally:
        dest.close()


def test_changes_upsert_and_delete(cfg):
    _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)])
    result = _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2}, Operation.DELETE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
        ],
    )
    assert _users(cfg) == [(1, "Ada2"), (3, "Cy")]
    assert (result.records_inserted, result.records_updated, result.records_deleted) == (1, 1, 1)


def test_a_change_batch_writes_nothing_for_a_change_the_table_already_has(cfg):
    # A batch replayed after a lost checkpoint, or an update to a column the pipeline doesn't copy.
    for delete in (DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE, DeleteStrategy.IGNORE):
        _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)], delete=delete)
        first = _stamp(cfg)
        result = _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.UPDATE)], delete=delete)
        assert (result.records_inserted, result.records_updated, result.records_deleted) == (0, 0, 0), delete
        assert _stamp(cfg) == first


def test_ignore_skips_deletes_and_keeps_the_last_change_before_one(cfg):
    _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada"}, Operation.INSERT),
            _rec({"id": 1}, Operation.DELETE),
        ],
        delete=DeleteStrategy.IGNORE,
    )
    assert _users(cfg) == [(1, "Ada")]


def test_a_truncate_clears_the_table_and_only_later_changes_apply(cfg):
    _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)])
    _apply(
        cfg,
        [
            _rec({"id": 2, "name": "Bo"}, Operation.INSERT),
            _rec({}, Operation.TRUNCATE),
            _rec({"id": 3, "name": "Cy"}, Operation.INSERT),
        ],
    )
    assert _users(cfg) == [(3, "Cy")]


def test_a_column_an_event_left_out_keeps_the_newest_value_sent(cfg):
    # wal2json leaves unchanged TOASTed values out of an UPDATE.
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "bio": "text"})
    _apply(cfg, [_rec({"id": 1, "name": "Ada", "bio": "long"}, Operation.INSERT)], schema=schema)
    _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2, "name": "Bo", "bio": "b1"}, Operation.INSERT),
            _rec({"id": 2, "name": "Bo2"}, Operation.UPDATE),
        ],
        schema=schema,
    )
    assert sorted(_sql(cfg, "SELECT id, name, bio FROM {s}.users")) == [(1, "Ada2", "long"), (2, "Bo2", "b1")]


def test_a_full_snapshot_deletes_keys_it_no_longer_has(cfg):
    _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)])
    _apply(cfg, [_rec({"id": 2, "name": "Bo"}, Operation.INSERT)], full_snapshot=True)
    assert _users(cfg) == [(2, "Bo")]


@pytest.mark.parametrize("delete", [DeleteStrategy.HARD_DELETE, DeleteStrategy.SOFT_DELETE])
def test_an_empty_full_snapshot_never_empties_the_table(cfg, delete):
    _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)])
    for staged in ([], [_rec({"id": 1}, Operation.DELETE)]):
        with pytest.raises(RuntimeError, match="refusing to remove the 2 rows"):
            _apply(cfg, staged, delete=delete, full_snapshot=True)
    assert _users(cfg) == [(1, "Ada"), (2, "Bo")]
    assert _sql(cfg, "SELECT COUNT(*) FROM {s}.users WHERE _deleted_at IS NOT NULL") == [(0,)]


# #192: SOFT_DELETE on a change batch.


def _marked(cfg):
    return sorted(_sql(cfg, "SELECT id, CASE WHEN _deleted_at IS NULL THEN 0 ELSE 1 END FROM {s}.users"))


def test_soft_delete_marks_a_deleted_key_and_clears_a_returning_one(cfg):
    soft = DeleteStrategy.SOFT_DELETE
    _apply(
        cfg,
        [_rec({"id": 1, "name": "Ada"}, Operation.INSERT), _rec({"id": 2, "name": "Bo"}, Operation.INSERT)],
        delete=soft,
    )
    result = _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({"id": 2}, Operation.DELETE),
            _rec({"id": 9}, Operation.DELETE),  # never in the table: left alone
        ],
        delete=soft,
    )
    assert _users(cfg) == [(1, "Ada2"), (2, "Bo")]
    assert _marked(cfg) == [(1, 0), (2, 1)]
    assert (result.records_updated, result.records_deleted) == (1, 1)
    # Marked once: the time it was first deleted stays.
    marked = _sql(cfg, "SELECT _deleted_at FROM {s}.users WHERE id = 2")
    assert _apply(cfg, [_rec({"id": 2}, Operation.DELETE)], delete=soft).records_deleted == 0
    assert _sql(cfg, "SELECT _deleted_at FROM {s}.users WHERE id = 2") == marked
    # Changed again after its delete, it is live again.
    _apply(cfg, [_rec({"id": 2}, Operation.DELETE), _rec({"id": 2, "name": "Bo2"}, Operation.INSERT)], delete=soft)
    assert _users(cfg) == [(1, "Ada2"), (2, "Bo2")]
    assert _marked(cfg) == [(1, 0), (2, 0)]


def test_soft_delete_marks_what_a_truncate_or_a_full_snapshot_lacks(cfg):
    soft = DeleteStrategy.SOFT_DELETE
    _apply(
        cfg, [_rec({"id": i, "name": n}, Operation.INSERT) for i, n in [(1, "Ada"), (2, "Bo"), (3, "Cy")]], delete=soft
    )
    result = _apply(cfg, [_rec({}, Operation.TRUNCATE), _rec({"id": 2, "name": "Bo2"}, Operation.INSERT)], delete=soft)
    assert _marked(cfg) == [(1, 1), (2, 0), (3, 1)]
    # Key 2, brought back after the truncate, is updated and never counted as deleted, as on Delta.
    assert (result.records_updated, result.records_deleted) == (1, 2)
    result = _apply(cfg, [_rec({"id": 1, "name": "Ada"}, Operation.INSERT)], delete=soft, full_snapshot=True)
    assert _marked(cfg) == [(1, 0), (2, 1), (3, 1)]
    assert result.records_deleted == 1


# Schema evolution ------------------------------------------------------------------------


def test_columns_are_added_widened_and_reported(cfg):
    _load(
        cfg,
        [_rec({"id": 1, "name": "Ada"})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "character varying(10)", "gone": "text"},
        ),
    )
    _, changes = _load(
        cfg,
        [_rec({"id": 1, "name": "Ada", "email": "a@x"})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "character varying(50)", "email": "text"},
        ),
    )
    assert _type(cfg, "users", "name") == "nvarchar(50)"
    assert changes.changes == [
        {"column": "name", "change": "widened", "from": "nvarchar(10)", "to": "nvarchar(50)"},
        {"column": "email", "change": "added", "to": "nvarchar(max)"},
    ]
    assert changes.not_in_source == ["gone"]


def test_stop_refuses_an_incompatible_change(cfg):
    _load(cfg, [_rec({"id": 1, "name": "abc"})])
    with pytest.raises(PipelineConfigError, match="rebuild the column when its type changes"):
        _load(
            cfg,
            [_rec({"id": 1, "name": 5})],
            schema=SourceSchema(
                stream="users",
                columns={"id": "integer", "name": "integer"},
            ),
        )
    assert _type(cfg, "users", "name") == "nvarchar(max)"


def test_rebuild_converts_in_place_when_every_value_round_trips(cfg):
    _load(
        cfg,
        [_rec({"id": 1, "name": 7})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "integer"},
        ),
    )
    _, changes = _load(cfg, [_rec({"id": 2, "name": "x"})], policy=REBUILD)
    assert _type(cfg, "users", "name") == "nvarchar(max)"
    assert changes.changes == [{"column": "name", "change": "converted", "from": "int", "to": "nvarchar(max)"}]
    assert _users(cfg) == [(1, "7"), (2, "x")]


@pytest.mark.parametrize("stored", ["abc", "007"])
def test_rebuild_keeps_values_it_cannot_convert_and_refills_under_append(cfg, stored):
    _load(cfg, [_rec({"id": 1, "name": stored})], write_mode=WriteMode.APPEND)
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "integer"})
    kept = _kept_name("name", set())
    _, changes = _load(
        cfg,
        [_rec({"id": 1, "name": 5}), _rec({"id": 2, "name": 6})],
        schema=schema,
        write_mode=WriteMode.APPEND,
        policy=REBUILD,
    )
    assert changes.changes == [
        {"column": "name", "change": "kept_as", "from": "nvarchar(max)", "to": "int", "kept_as": kept},
    ]
    assert changes.not_in_source == []
    assert sorted(_sql(cfg, f"SELECT id, name, {kept} FROM {{s}}.users")) == [(1, 5, stored), (2, 6, None)]
    assert _mark(cfg, "users", "name") is None
    assert _mark(cfg, "users", kept).startswith("DataRoute: kept")


def test_a_rebuild_still_owed_is_found_again_by_the_next_run(cfg):
    _load(cfg, [_rec({"id": 1, "name": "abc"})])
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "integer"})
    dest = _dest(cfg)
    try:
        assert dest.prepare_staging_table(STAGING, "users", schema, PK, type_change=REBUILD).refill == ["name"]
    finally:
        dest.close()
    assert _mark(cfg, "users", "name").startswith("DataRoute: refilling")
    dest = _dest(cfg)
    try:
        again = dest.prepare_staging_table(STAGING, "users", schema, PK, type_change=REBUILD)
    finally:
        dest.close()
    assert (again.refill, again.changes) == (["name"], [])


def test_rebuild_and_widening_never_touch_a_key_column(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    with pytest.raises(PipelineConfigError, match="part of the primary key"):
        _load(
            cfg,
            [_rec({"id": "a", "name": "Ada"})],
            policy=REBUILD,
            schema=SourceSchema(stream="users", columns={"id": "uuid", "name": "text"}),
        )
    with pytest.raises(PipelineConfigError, match="can't change a key column's type"):
        _load(
            cfg,
            [_rec({"id": 1, "name": "Ada"})],
            schema=SourceSchema(stream="users", columns={"id": "bigint", "name": "text"}),
        )
    assert _type(cfg, "users", "id") == "int"


def test_two_long_columns_rebuilt_in_one_run_get_kept_names_of_their_own(cfg):
    # Both names are cut to the same 112 characters before the suffix; the second rebuild chose
    # the name the first had just taken (#329, found on Postgres).
    a, b = "m" * 119 + "a", "m" * 119 + "b"
    _load(
        cfg,
        [_rec({"id": 1, a: "abc", b: "def"})],
        write_mode=WriteMode.APPEND,
        schema=SourceSchema(stream="users", columns={"id": "integer", a: "text", b: "text"}),
    )
    _, changes = _load(
        cfg,
        [_rec({"id": 2, a: 5, b: 6})],
        write_mode=WriteMode.APPEND,
        policy=REBUILD,
        schema=SourceSchema(stream="users", columns={"id": "integer", a: "integer", b: "integer"}),
    )
    kept = [c["kept_as"] for c in changes.changes if c["change"] == "kept_as"]
    assert len(kept) == 2 and len(set(kept)) == 2


def test_a_rebuild_keeps_an_indexed_column_it_could_have_converted(cfg):
    # The ALTER fails on the index; the column is kept instead, and its index goes with it.
    _load(
        cfg,
        [_rec({"id": 1, "name": "7"})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "character varying(10)"},
        ),
    )
    _sql(cfg, "CREATE INDEX ix_name ON {s}.users (name)")
    _, changes = _load(
        cfg,
        [_rec({"id": 1, "name": 7})],
        policy=TypeChangePolicy.REBUILD,
        schema=SourceSchema(stream="users", columns={"id": "integer", "name": "integer"}),
    )
    kept = changes.changes[0]["kept_as"]
    assert changes.changes[0]["change"] == "kept_as"
    assert _type(cfg, "users", "name") == "int"
    assert _sql(cfg, f"SELECT id, name, {kept} FROM {{s}}.users") == [(1, 7, "7")]


def test_a_conversion_sql_server_refuses_outright_is_a_keep(cfg):
    # uniqueidentifier to int is error 529, not a NULL from TRY_CONVERT.
    ref = uuid.uuid4()
    _load(
        cfg,
        [_rec({"id": 1, "name": str(ref)})],
        schema=SourceSchema(stream="users", columns={"id": "integer", "name": "uuid"}),
    )
    _, changes = _load(
        cfg,
        [_rec({"id": 1, "name": 7})],
        policy=TypeChangePolicy.REBUILD,
        schema=SourceSchema(stream="users", columns={"id": "integer", "name": "integer"}),
    )
    kept = changes.changes[0]["kept_as"]
    assert _sql(cfg, f"SELECT id, name, CAST({kept} AS nvarchar(36)) FROM {{s}}.users") == [
        (1, 7, str(ref).upper()),
    ]


def test_an_index_blocks_a_type_widening_but_not_a_longer_text(cfg):
    _load(
        cfg,
        [_rec({"id": 1, "name": "Ada", "score": 1})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "character varying(10)", "score": "integer"},
        ),
    )
    _sql(cfg, "CREATE INDEX ix_name ON {s}.users (name)")
    _sql(cfg, "CREATE INDEX ix_score ON {s}.users (score)")
    _load(
        cfg,
        [_rec({"id": 1, "name": "Ada", "score": 1})],
        schema=SourceSchema(
            stream="users",
            columns={"id": "integer", "name": "character varying(20)", "score": "integer"},
        ),
    )
    assert _type(cfg, "users", "name") == "nvarchar(20)"
    with pytest.raises(PipelineConfigError, match="an index, a constraint or a schema-bound view"):
        _load(
            cfg,
            [_rec({"id": 1, "name": "Ada", "score": 1})],
            schema=SourceSchema(
                stream="users",
                columns={"id": "integer", "name": "character varying(20)", "score": "bigint"},
            ),
        )
    assert _type(cfg, "users", "score") == "int"


# End to end: a Postgres table into SQL Server through the executor --------------------------


def test_a_postgres_table_reaches_sql_server_through_a_run(cfg, pg_config, session, tenant):
    import psycopg2

    from ferryman.connectors.registry import ConnectorRegistry
    from ferryman.connectors.sources.postgres import PostgresSource
    from ferryman.db.models.connection import Connection
    from ferryman.db.models.pipeline import Pipeline
    from ferryman.enums import PipelineStatus, ReadStrategy, RunStatus, ScheduleType
    from ferryman.worker.executor import RunExecutor, staging_table_name

    src = psycopg2.connect(**pg_config)
    src.autocommit = True
    with src.cursor() as cur:
        cur.execute("CREATE SCHEMA src")
        cur.execute(
            "CREATE TABLE src.users (id int PRIMARY KEY, name text, price numeric(10,2), seen timestamptz, doc jsonb)"
        )
        cur.execute(
            "INSERT INTO src.users VALUES (1, 'Ada', 9.50, '2026-01-02 03:04:05+00', '{\"a\": 1}'), "
            "(2, NULL, NULL, NULL, NULL)"
        )
    src.close()

    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="src",
        connector="postgres",
        config={**pg_config, "schema": "src"},
    )
    dc = Connection(
        is_destination=True, id=uuid.uuid4(), tenant_id=tenant.id, name="dst", connector="azuresql", config=cfg
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="to-sql-server",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream="users",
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
    registry.register_destination(AzureSqlDestination)

    RunExecutor(session=session, registry=registry, worker_id="w0").execute(run.id)

    session.refresh(run)
    assert run.status == RunStatus.SUCCEEDED, run.error_message
    assert run.records_written == 2
    assert sorted(_sql(cfg, "SELECT id, name, price, CONVERT(nvarchar(40), seen, 127), doc FROM {s}.users")) == [
        (1, "Ada", Decimal("9.50"), "2026-01-02T03:04:05Z", '{"a": 1}'),
        (2, None, None, None, None),
    ]
    assert _type(cfg, "users", "seen") == "datetimeoffset(6)"
    assert _sql(cfg, "SELECT OBJECT_ID(?)", f"{cfg['schema']}.{staging_table_name(pipeline.id)}") == [(None,)]


KEYED = SourceSchema(stream="users", columns={"id": "integer", "n": "integer", "name": "text"}, not_null={"id", "n"})


def _primary_key(cfg, table="users"):
    rows = _sql(
        cfg,
        "SELECT c.name FROM sys.key_constraints kc "
        "JOIN sys.index_columns ic ON ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id "
        "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id "
        "WHERE kc.parent_object_id = OBJECT_ID(?) AND kc.type = 'PK' ORDER BY ic.key_ordinal",
        f"{cfg['schema']}.{table}",
    )
    return [r[0] for r in rows]


def test_an_edited_key_replaces_the_primary_key_the_old_one_made(cfg):
    # #133: the table made with PRIMARY KEY (id) kept it after the key became (id, n), and every
    # merge then failed on it and was retried until retries ran out.
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id"])
    assert _primary_key(cfg) == ["id"]

    _, changes = _load(
        cfg,
        [_rec({"id": 1, "n": 1, "name": "a"}), _rec({"id": 1, "n": 2, "name": "b"})],
        schema=KEYED,
        pk=["id", "n"],
    )

    assert _primary_key(cfg) == []
    assert {"column": "id, n", "change": "key_replaced", "from": "id", "to": "id, n"} in changes.changes
    assert sorted(_sql(cfg, "SELECT id, n, name FROM {s}.users")) == [(1, 1, "a"), (1, 2, "b")]


def test_a_key_within_the_old_primary_key_keeps_it(cfg):
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id", "n"])

    _, changes = _load(cfg, [_rec({"id": 2, "n": 1, "name": "b"})], schema=KEYED, pk=["id"])

    assert _primary_key(cfg) == ["id", "n"]
    assert not [c for c in changes.changes if c["change"] == "key_replaced"]


def test_a_column_that_leaves_the_key_and_takes_null_replaces_the_old_primary_key(cfg):
    # (id) is within (id, n), but n may now be NULL, which a PRIMARY KEY column never takes.
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id", "n"])
    loose = SourceSchema(stream="users", columns=KEYED.columns, not_null={"id"})

    _, changes = _load(cfg, [_rec({"id": 2, "n": None, "name": "b"})], schema=loose, pk=["id"])

    assert _primary_key(cfg) == []
    assert {"column": "id", "change": "key_replaced", "from": "id, n", "to": "id"} in changes.changes
    assert {"column": "n", "change": "not_null_dropped"} in changes.changes
    assert sorted(_sql(cfg, "SELECT id, n FROM {s}.users")) == [(1, 1), (2, None)]


def test_a_failed_key_change_keeps_the_old_primary_key_through_a_rebuild(cfg):
    # A rebuild commits before it alters; one in the same run as a key change used to commit the
    # old key's drop, and the new key's duplicates then left the table with no key at all.
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"}), _rec({"id": 2, "n": 1, "name": "b"})], schema=KEYED, pk=["id"])
    retyped = SourceSchema(stream="users", columns={**KEYED.columns, "name": "integer"}, not_null=KEYED.not_null)

    with pytest.raises(PipelineConfigError, match="duplicate primary keys"):
        _load(cfg, [_rec({"id": 3, "n": 2, "name": 1})], schema=retyped, pk=["n"], policy=TypeChangePolicy.REBUILD)

    assert _primary_key(cfg) == ["id"]
    assert _type(cfg, "users", "name") == "nvarchar(max)"


def test_an_old_primary_key_something_depends_on_is_a_config_error(cfg):
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id"])
    _sql(cfg, "CREATE TABLE {s}.orders (user_id int REFERENCES {s}.users (id))")

    with pytest.raises(PipelineConfigError, match=r"users's primary key \(id\).*foreign key"):
        _load(cfg, [_rec({"id": 1, "n": 2, "name": "b"})], schema=KEYED, pk=["id", "n"])
    assert _primary_key(cfg) == ["id"]


CODED = SourceSchema(stream="users", columns={"id": "integer", "code": "text", "name": "text"}, not_null={"id", "code"})


def _collation(cfg, table, column):
    (row,) = _sql(
        cfg,
        "SELECT collation_name FROM sys.columns WHERE object_id = OBJECT_ID(?) AND name = ?",
        f"{cfg['schema']}.{table}",
        column,
    )
    return row[0]


def test_a_text_column_that_joins_the_key_takes_a_key_column_s_form(cfg):
    # It was nvarchar(max), which can't be indexed: making the unique index on the new key failed,
    # a plain error retried until retries ran out. It becomes nvarchar(450) under the binary
    # collation, as a key column is made, so keys differing only in case are two rows.
    _load(cfg, [_rec({"id": 1, "code": "a", "name": "x"})], schema=CODED, pk=["id"])
    assert _type(cfg, "users", "code") == "nvarchar(max)"

    _, changes = _load(
        cfg,
        [_rec({"id": 1, "code": "a", "name": "x"}), _rec({"id": 1, "code": "A", "name": "y"})],
        schema=CODED,
        pk=["id", "code"],
    )

    assert _type(cfg, "users", "code") == "nvarchar(450)"
    assert _collation(cfg, "users", "code") == "Latin1_General_100_BIN2"
    assert {"column": "code", "change": "converted", "from": "nvarchar(max)", "to": "nvarchar(450)"} in changes.changes
    assert sorted(_sql(cfg, "SELECT id, code, name FROM {s}.users")) == [(1, "A", "y"), (1, "a", "x")]


def test_a_column_too_long_to_join_the_key_is_a_config_error(cfg):
    _load(cfg, [_rec({"id": 1, "code": "c" * 500, "name": "x"})], schema=CODED, pk=["id"])

    with pytest.raises(PipelineConfigError, match=r"users\.code is now part of the key.*450 characters"):
        _load(cfg, [_rec({"id": 1, "code": "short", "name": "x"})], schema=CODED, pk=["id", "code"])
    assert _type(cfg, "users", "code") == "nvarchar(max)"


def test_a_bounded_column_that_joins_the_key_takes_the_source_s_wider_type(cfg):
    # Not yet indexed, it can still widen: changed to the key collation alone, it stayed at 10
    # characters, refused longer values, and the next run's widening then hit the index.
    narrow = SourceSchema(
        stream="users", columns={**CODED.columns, "code": "character varying(10)"}, not_null=CODED.not_null
    )
    wide = SourceSchema(
        stream="users", columns={**CODED.columns, "code": "character varying(20)"}, not_null=CODED.not_null
    )
    _load(cfg, [_rec({"id": 1, "code": "a", "name": "x"})], schema=narrow, pk=["id"])

    _, changes = _load(cfg, [_rec({"id": 1, "code": "c" * 15, "name": "y"})], schema=wide, pk=["id", "code"])
    _, again = _load(cfg, [_rec({"id": 2, "code": "c" * 20, "name": "z"})], schema=wide, pk=["id", "code"])

    assert _type(cfg, "users", "code") == "nvarchar(20)"
    assert _collation(cfg, "users", "code") == "Latin1_General_100_BIN2"
    assert {"column": "code", "change": "widened", "from": "nvarchar(10)", "to": "nvarchar(20)"} in changes.changes
    assert again.changes == []
    assert len(_sql(cfg, "SELECT 1 FROM {s}.users")) == 3


def test_unbounded_text_that_joins_the_key_never_takes_a_padded_type(cfg):
    # With the source now character(10), the key type is nchar(10): converting into it padded every
    # stored value with spaces, under any type_change. It takes the widest key form instead, which
    # holds every value of the source's.
    padded = SourceSchema(stream="users", columns={**CODED.columns, "code": "character(10)"}, not_null=CODED.not_null)
    _load(cfg, [_rec({"id": 1, "code": "a", "name": "x"})], schema=CODED, pk=["id"])

    _, changes = _load(cfg, [_rec({"id": 2, "code": "b", "name": "y"})], schema=padded, pk=["id", "code"])

    assert _type(cfg, "users", "code") == "nvarchar(450)"
    assert {"column": "code", "change": "converted", "from": "nvarchar(max)", "to": "nvarchar(450)"} in changes.changes
    assert sorted(_sql(cfg, "SELECT id, code FROM {s}.users")) == [(1, "a"), (2, "b")]


def test_a_key_changed_and_back_drops_the_unique_index_of_the_key_between(cfg):
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id", "n"])
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id"])

    _load(
        cfg, [_rec({"id": 1, "n": 1, "name": "a"}), _rec({"id": 1, "n": 2, "name": "b"})], schema=KEYED, pk=["id", "n"]
    )

    assert _primary_key(cfg) == ["id", "n"]
    assert sorted(_sql(cfg, "SELECT id, n FROM {s}.users")) == [(1, 1), (1, 2)]


def test_a_column_that_joins_the_key_with_another_type_is_a_config_error(cfg):
    # nvarchar(max) can't be indexed: making the index on it failed, a plain error retried until
    # retries ran out, where a key column's type change is refused as a rebuild refuses it.
    _load(cfg, [_rec({"id": 1, "code": "a", "name": "x"})], schema=CODED, pk=["id"])
    retyped = SourceSchema(stream="users", columns={**CODED.columns, "code": "integer"}, not_null=CODED.not_null)

    with pytest.raises(
        PipelineConfigError, match=r"users\.code: nvarchar\(max\) -> int\. It is part of the primary key"
    ):
        _load(cfg, [_rec({"id": 2, "code": 7, "name": "y"})], schema=retyped, pk=["id", "code"])
    assert _primary_key(cfg) == ["id"]
    assert _type(cfg, "users", "code") == "nvarchar(max)"


def test_an_index_under_the_key_index_s_name_that_can_t_hold_the_key_is_replaced(cfg):
    # Not unique, on the key's columns: kept, making the key's index failed on its name, a plain
    # error retried until retries ran out.
    _load(cfg, [_rec({"id": 1, "n": 1, "name": "a"})], schema=KEYED, pk=["id", "n"])
    index = _unique_index_name("users")
    _sql(cfg, f"CREATE INDEX {index} ON {{s}}.users (id)")

    _load(cfg, [_rec({"id": 2, "n": 1, "name": "b"})], schema=KEYED, pk=["id"])

    assert _sql(
        cfg,
        "SELECT is_unique FROM sys.indexes WHERE object_id = OBJECT_ID(?) AND name = ?",
        f"{cfg['schema']}.users",
        index,
    ) == [(True,)]


def test_a_column_missing_from_staging_keeps_its_values(cfg):
    # One the pipeline stopped copying (#210), or that left the source: a row updated without it
    # keeps its value, and a row inserted since has none.
    wide = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "secret": "text"})
    _load(cfg, [_rec({"id": 1, "name": "Ada", "secret": "s1"})], schema=wide)
    _load(cfg, [_rec({"id": 1, "name": "Ann"}), _rec({"id": 2, "name": "Bo"})])
    assert sorted(_sql(cfg, "SELECT id, name, secret FROM {s}.users")) == [(1, "Ann", "s1"), (2, "Bo", None)]


def test_a_not_null_column_copied_again_waits_for_its_empty_rows_to_be_filled(cfg):
    # Copied again (#210) with rows inserted while it was left out: every run ended CONFIG_ERROR
    # setting it NOT NULL, before the read that would fill them.
    def nullable():
        return _sql(
            cfg, "SELECT is_nullable FROM sys.columns WHERE object_id = OBJECT_ID('{s}.users') AND name = 'secret'"
        )[0][0]

    wide = SourceSchema(
        stream="users", columns={"id": "integer", "name": "text", "secret": "text"}, not_null={"id", "secret"}
    )
    _load(cfg, [_rec({"id": 1, "name": "Ada", "secret": "s1"})], schema=wide)
    assert not nullable()
    _load(cfg, [_rec({"id": 2, "name": "Bo"})])
    _load(cfg, [_rec({"id": 1, "name": "Ada", "secret": "s1"})], schema=wide)
    assert nullable()
    _load(cfg, [_rec({"id": 2, "name": "Bo", "secret": "s2"})], schema=wide)
    _load(cfg, [], schema=wide)
    assert not nullable()


# --- the catalog (#214) -------------------------------------------------------------------------


def test_the_catalog_describes_a_table_and_knows_one_it_lacks(cfg):
    _sql(
        cfg,
        "CREATE TABLE {s}.orders (region nvarchar(10) NOT NULL, id int NOT NULL, note varchar(20) NULL, "
        "total numeric(10,2) NULL, price decimal(8,3) NULL, CONSTRAINT pk_orders PRIMARY KEY (id, region))",
    )
    _sql(cfg, "INSERT INTO {s}.orders (region, id, note) VALUES (N'eu', 1, NULL)")
    dest = _dest(cfg)
    try:
        table = dest.describe_table(cfg["schema"], "orders")
        assert dest.describe_table(cfg["schema"], "gone") is None
    finally:
        dest.close()
    assert [(c.name, c.type, c.nullable) for c in table.columns] == [
        ("region", "nvarchar(10)", False),
        ("id", "int", False),
        ("note", "varchar(20)", True),
        # Each by the name it was declared with.
        ("total", "numeric(10,2)", True),
        ("price", "decimal(8,3)", True),
    ]
    assert table.key == ["id", "region"]
    assert table.rows == 1 and table.bytes is None


def test_the_catalog_names_a_clr_type_column(cfg):
    # geography, geometry and hierarchyid share one system_type_id, which TYPE_NAME can't name.
    _sql(cfg, "CREATE TABLE {s}.places (id int NOT NULL PRIMARY KEY, spot geography NULL, node hierarchyid NULL)")
    dest = _dest(cfg)
    try:
        table = dest.describe_table(cfg["schema"], "places")
    finally:
        dest.close()
    assert [(c.name, c.type) for c in table.columns] == [("id", "int"), ("spot", "geography"), ("node", "hierarchyid")]


def test_a_clr_column_the_source_lacks_does_not_fail_the_run(cfg):
    # #258: geography, geometry and hierarchyid share one system_type_id that TYPE_NAME can't
    # name, so the table's columns were read with a NULL type and every run failed on it.
    _sql(
        cfg,
        "CREATE TABLE {s}.users (id int NOT NULL PRIMARY KEY, name nvarchar(50), place geography, "
        "shape geometry, node hierarchyid)",
    )

    _load(cfg, [_rec({"id": 1, "name": "a"})])
    _load(cfg, [_rec({"id": 1, "name": "b"}), _rec({"id": 2, "name": "c"})])
    _apply(cfg, [_rec({"id": 2, "name": "d"}, Operation.UPDATE)])

    assert _users(cfg) == [(1, "b"), (2, "d")]
    assert [_type(cfg, "users", c) for c in ("place", "shape", "node")] == ["geography", "geometry", "hierarchyid"]


@pytest.mark.parametrize(
    "declared, source, becomes",
    [
        ("varchar(100)", "character varying(50)", "nvarchar(100)"),
        ("varchar(20)", "character varying(50)", "nvarchar(50)"),
        ("varchar(50)", "text", "nvarchar(max)"),
        ("varchar(max)", "character varying(50)", "nvarchar(max)"),
        ("char(3)", "character varying(2)", "nvarchar(3)"),
        # A fixed-width source: nvarchar all the same, since converting into nchar pads every value,
        # which is no widening (review of #355).
        ("varchar(3)", "character(10)", "nvarchar(10)"),
        ("char(3)", "character(10)", "nvarchar(10)"),
        ("varchar(10)", "character(10)", "nvarchar(10)"),
    ],
)
def test_an_existing_varchar_column_becomes_unicode_and_keeps_its_length(cfg, declared, source, becomes):
    # #255: the widening rule read the wrong way round, so a varchar column on a table made
    # first passed for holding every nvarchar value: a character outside its code page was
    # stored as "?" and the run SUCCEEDED. It is widened to Unicode, as long as the longer of
    # the two, so the values it has and the ones the source sends all fit.
    _sql(cfg, f"CREATE TABLE {{s}}.users (id int NOT NULL PRIMARY KEY, name {declared} COLLATE Latin1_General_CI_AS)")
    _sql(cfg, "INSERT INTO {s}.users (id, name) VALUES (9, 'ab')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": source})

    _, changes = _load(cfg, [_rec({"id": 1, "name": "\u03a9\u4e2d"})], schema=schema)

    assert _type(cfg, "users", "name") == becomes
    assert {"column": "name", "change": "widened", "from": declared, "to": becomes} in changes.changes
    stored = dict(_sql(cfg, "SELECT id, name FROM {s}.users"))
    assert stored[1] == "\u03a9\u4e2d"
    assert stored[9].rstrip() == "ab"


def test_a_varchar_column_s_length_is_checked_in_bytes(cfg):
    # #255: a varchar's length is bytes, and the check counted characters: under a UTF-8
    # collation a value that passed was still cut by CONVERT.
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter([_rec({"id": 1, "name": "\u00e9\u00e9\u00e9"})]))
        staging = dest._staging(STAGING)
        utf8 = {"type": "varchar(3)", "nullable": True, "collation": "Latin1_General_100_CI_AS_SC_UTF8"}
        latin = {"type": "varchar(3)", "nullable": True, "collation": "Latin1_General_CI_AS"}
        unicode_ = {"type": "nvarchar(3)", "nullable": True, "collation": "Latin1_General_CI_AS"}

        dest._check_lengths(staging, {"name": latin}, ["name"])
        dest._check_lengths(staging, {"name": unicode_}, ["name"])
        with pytest.raises(
            PipelineConfigError, match="^A value of column name is longer than the destination column's 3 bytes.$"
        ):
            dest._check_lengths(staging, {"name": utf8}, ["name"])
    finally:
        dest.close()


@pytest.mark.parametrize(
    "delete, counts",
    [
        # inserted, updated, deleted, skipped
        (DeleteStrategy.HARD_DELETE, (1, 1, 1, 3)),
        (DeleteStrategy.SOFT_DELETE, (1, 1, 1, 3)),
        (DeleteStrategy.IGNORE, (1, 1, 0, 4)),
    ],
)
def test_a_change_batch_counts_the_events_that_wrote_nothing(cfg, delete, counts):
    # #245: a change batch reported no skipped rows at all. It counts the events that wrote
    # nothing, as a full load does: here the unchanged update of 2, the insert of 4 its update
    # replaced, the delete of 9 the table never had, and under IGNORE the delete of 3 as well.
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"}), _rec({"id": 3, "name": "Cy"})])

    result = _apply(
        cfg,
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


def test_the_rows_a_truncate_removes_are_not_taken_off_the_skipped_count(cfg):
    # One event removes many: the update before it and the TRUNCATE itself wrote nothing.
    _load(cfg, [_rec({"id": 1, "name": "Ada"}), _rec({"id": 2, "name": "Bo"}), _rec({"id": 3, "name": "Cy"})])

    result = _apply(
        cfg,
        [
            _rec({"id": 1, "name": "Ada2"}, Operation.UPDATE),
            _rec({}, Operation.TRUNCATE),
            _rec({"id": 5, "name": "Eve"}, Operation.INSERT),
        ],
    )

    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (1, 3, 2)


def test_a_varchar_key_column_is_kept_and_refuses_a_character_it_cannot_store(cfg):
    # Review of #355: an indexed key column can't be altered, so widening it to nvarchar stopped
    # every run on a table keyed on a varchar, plain ASCII included, which ran before. It is
    # kept, and a character its code page lacks is refused where CONVERT would store another.
    _sql(
        cfg,
        "CREATE TABLE {s}.users (code varchar(100) COLLATE Latin1_General_CI_AS NOT NULL PRIMARY KEY, "
        "name nvarchar(50))",
    )
    schema = SourceSchema(stream="users", columns={"code": "character varying(50)", "name": "text"})

    _load(cfg, [_rec({"code": "abc", "name": "a"})], schema=schema, pk=["code"])
    _load(
        cfg, [_rec({"code": "abc", "name": "b"}), _rec({"code": "d\u00e9f", "name": "c"})], schema=schema, pk=["code"]
    )

    assert _type(cfg, "users", "code") == "varchar(100)"
    assert sorted(_sql(cfg, "SELECT code, name FROM {s}.users")) == [("abc", "b"), ("d\u00e9f", "c")]
    with pytest.raises(
        PipelineConfigError,
        match="column code has a character the destination column's type, varchar\\(100\\), can't store",
    ):
        _load(cfg, [_rec({"code": "\u03a9", "name": "x"})], schema=schema, pk=["code"])
    assert len(_sql(cfg, "SELECT code FROM {s}.users")) == 2


def test_a_delete_after_a_truncate_removes_nothing_of_its_own(cfg):
    # Review of #355: the row is the TRUNCATE's to remove, so both events wrote nothing.
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    result = _apply(cfg, [_rec({}, Operation.TRUNCATE), _rec({"id": 1}, Operation.DELETE)])
    assert (result.records_inserted, result.records_deleted, result.records_skipped) == (0, 1, 2)


def test_a_varchar_key_in_another_code_page_than_the_database_s_is_written_in_its_own(cfg):
    # Second review of #355: the value was converted to varchar first, in the database's code
    # page, and given the column's collation after. A Greek key in a Latin1 database passed
    # the character check, which reads the column's code page, and was then stored as another
    # letter, onto another row's key.
    _sql(cfg, "CREATE TABLE {s}.users (code varchar(100) COLLATE Greek_CI_AS NOT NULL PRIMARY KEY, name nvarchar(50))")
    schema = SourceSchema(stream="users", columns={"code": "character varying(50)", "name": "text"})

    _load(cfg, [_rec({"code": "Ω", "name": "omega"}), _rec({"code": "O", "name": "latin"})], schema=schema, pk=["code"])
    dest = _dest(cfg)
    try:
        changes = dest.prepare_staging_table(STAGING, "users", schema, ["code"])
        dest.write_staging(
            STAGING,
            iter(
                [
                    _rec({"code": "αβ", "name": "ab"}, Operation.INSERT),
                    _rec({"code": "Ω", "name": "omega2"}, Operation.UPDATE),
                ]
            ),
        )
        dest.apply_changes(STAGING, "users", ["code"], DeleteStrategy.HARD_DELETE, refill=changes.refill)
    finally:
        dest.close()

    assert sorted(_sql(cfg, "SELECT CONVERT(nvarchar(100), code), name FROM {s}.users")) == [
        ("O", "latin"),
        ("Ω", "omega2"),
        ("αβ", "ab"),
    ]


def _exact(text):
    from ferryman.connectors.sources.azure_sql import _exact_value

    return _exact_value(text)


SEVEN = SourceSchema(
    stream="users",
    columns={
        "id": "integer",
        "at": "timestamp(7) without time zone",
        "seen": "timestamp(7) with time zone",
        "clock": "time(7) without time zone",
    },
)


def test_seven_fractional_digits_are_written_whole(cfg):
    # SQL Server to SQL Server keeps every digit (#264): the column is made with seven, and the
    # value is staged as its whole text, not as Python's microseconds.
    _sql(cfg, "DROP TABLE IF EXISTS {s}.users")
    record = {
        "id": 1,
        "at": _exact("2024-01-02 03:04:05.1234567"),
        "seen": _exact("2024-01-02 03:04:05.1234567 +01:00"),
        "clock": _exact("03:04:05.1234567"),
    }
    _load(cfg, [_rec(record)], schema=SEVEN)
    assert _sql(
        cfg,
        "SELECT CONVERT(varchar(40), at, 121), CONVERT(varchar(40), seen, 121), CONVERT(varchar(40), clock, 121) "
        "FROM {s}.users",
    ) == [("2024-01-02 03:04:05.1234567", "2024-01-02 03:04:05.1234567 +01:00", "03:04:05.1234567")]
    assert AzureSqlDestination.lossy_columns(SEVEN.columns, ["id"]) == []


def test_a_six_digit_column_takes_the_seventh_by_widening(cfg):
    # A table made before #264, its datetime2 at six digits: the source's seventh widens it, and the
    # row read again is written with every digit.
    _sql(cfg, "DROP TABLE IF EXISTS {s}.users")
    _sql(cfg, "CREATE TABLE {s}.users (id int NOT NULL PRIMARY KEY, at datetime2(6))")
    _sql(cfg, "INSERT INTO {s}.users (id, at) VALUES (1, '2024-01-02 03:04:05.123456')")
    schema = SourceSchema(stream="users", columns={"id": "integer", "at": "timestamp(7) without time zone"})
    _, changes = _load(cfg, [_rec({"id": 1, "at": _exact("2024-01-02 03:04:05.1234567")})], schema=schema)
    assert {"column": "at", "change": "widened", "from": "datetime2(6)", "to": "datetime2(7)"} in changes.changes
    assert changes.data_loss == []
    assert _sql(cfg, "SELECT CONVERT(varchar(40), at, 121) FROM {s}.users") == [("2024-01-02 03:04:05.1234567",)]


def test_a_six_digit_key_column_is_kept_and_its_values_cut_not_rounded(cfg):
    # A key column can't be altered. It stays at six digits and the run records the cut; the value
    # is cut as the source once cut it, so .9999995 stays the key already written, where CONVERT
    # would round it into the next second and insert the row again.
    _sql(cfg, "DROP TABLE IF EXISTS {s}.users")
    schema = SourceSchema(stream="users", columns={"at": "timestamp without time zone", "name": "text"})
    _load(cfg, [_rec({"at": datetime(2024, 1, 2, 3, 4, 5, 999999), "name": "a"})], schema=schema, pk=["at"])
    seven = SourceSchema(stream="users", columns={"at": "timestamp(7) without time zone", "name": "text"})
    result, changes = _load(
        cfg, [_rec({"at": _exact("2024-01-02 03:04:05.9999995"), "name": "b"})], schema=seven, pk=["at"]
    )
    assert changes.data_loss == [
        {
            "column": "at",
            "kind": "FRACTION_CUT",
            "from": "timestamp(7) without time zone",
            "to": "datetime2(6)",
            "key": True,
        }
    ]
    assert (result.records_inserted, result.records_updated) == (0, 1)
    assert _sql(cfg, "SELECT CONVERT(varchar(40), at, 121), name FROM {s}.users") == [
        ("2024-01-02 03:04:05.999999", "b")
    ]


def test_lossy_columns_names_a_numeric_rounded_to_its_decimal():
    columns = {
        "free": "numeric",
        "fine": "numeric(12,4)",
        "deep": "numeric(60,40)",
        "whole": "numeric(50)",
        "at": "timestamp(7) without time zone",
    }
    assert AzureSqlDestination.lossy_columns(columns, ["free"]) == [
        {"column": "free", "kind": "NUMERIC_ROUNDED", "from": "numeric", "to": "decimal(38,18)", "key": True},
        {"column": "deep", "kind": "NUMERIC_ROUNDED", "from": "numeric(60,40)", "to": "decimal(38,38)", "key": False},
    ]


def test_a_key_column_with_fewer_than_six_digits_is_cut_to_them_not_rounded(cfg):
    # A key kept at three digits: .9999995 is .999, never rounded by CONVERT into the next second,
    # which would be another key.
    _sql(cfg, "DROP TABLE IF EXISTS {s}.users")
    _sql(cfg, "CREATE TABLE {s}.users (at datetime2(3) NOT NULL PRIMARY KEY, name nvarchar(20))")
    _sql(cfg, "INSERT INTO {s}.users (at, name) VALUES ('2024-01-02 03:04:05.999', 'a')")
    seven = SourceSchema(stream="users", columns={"at": "timestamp(7) without time zone", "name": "text"})
    result, changes = _load(
        cfg, [_rec({"at": _exact("2024-01-02 03:04:05.9999995"), "name": "b"})], schema=seven, pk=["at"]
    )
    assert [loss["to"] for loss in changes.data_loss] == ["datetime2(3)"]
    assert (result.records_inserted, result.records_updated) == (0, 1)
    assert _sql(cfg, "SELECT CONVERT(varchar(40), at, 121), name FROM {s}.users") == [("2024-01-02 03:04:05.999", "b")]


def _sql_dest(cfg) -> AzureSqlDestination:
    dest = AzureSqlDestination()
    dest.connect(cfg)
    return dest


def test_run_sql_runs_a_batch_and_commits(cfg):
    _sql(cfg, "CREATE TABLE {s}.orders (id int PRIMARY KEY, total int)")
    _sql(cfg, "INSERT INTO {s}.orders VALUES (1, 5), (2, 7)")
    dest = _sql_dest(cfg)
    try:
        rows = dest.run_sql(
            "SELECT sum(total) AS total INTO {s}.report FROM {s}.orders; "
            "UPDATE {s}.orders SET total = total + 1".replace("{s}", cfg["schema"])
        )
    finally:
        dest.close()
    assert rows == 2
    assert _sql(cfg, "SELECT total FROM {s}.report") == [(12,)]
    assert _sql(cfg, "SELECT total FROM {s}.orders ORDER BY id") == [(6,), (8,)]


def test_run_sql_reads_each_parameter_as_a_value_of_its_type(cfg):
    _sql(
        cfg,
        "CREATE TABLE {s}.seen (n bigint, amount decimal(38, 10), day date, at datetimeoffset, ok bit, "
        "note nvarchar(200), nothing bigint)",
    )
    values = {
        "params.n": Value(ParameterType.INTEGER, "42"),
        "params.amount": Value(ParameterType.NUMBER, "12.5000000001"),
        "params.day": Value(ParameterType.DATE, "2026-11-30"),
        "run.started_at": Value(ParameterType.TIMESTAMP, "2026-12-02T21:33:57.123456+00:00"),
        "params.ok": Value(ParameterType.BOOLEAN, "true"),
        "params.note": Value(ParameterType.TEXT, "it's ? text; DROP TABLE seen; -- \u00e9"),
        "params.nothing": Value(ParameterType.INTEGER, None),
    }
    dest = _sql_dest(cfg)
    try:
        rows = dest.run_sql(
            "INSERT INTO {s}.seen VALUES ({{ params.n }}, {{ params.amount }}, {{ params.day }}, {{ run.started_at }}, "
            "{{ params.ok }}, {{ params.note }}, {{ params.nothing }}); "
            "INSERT INTO {s}.seen (n) SELECT {{ params.n }} + 1".replace("{s}", cfg["schema"]),
            values,
        )
    finally:
        dest.close()
    assert rows == 1
    assert _sql(
        cfg,
        "SELECT n, amount, CONVERT(varchar(10), day, 23), "
        "CASE WHEN at = CAST('2026-12-02T21:33:57.123456+00:00' AS datetimeoffset) THEN 1 ELSE 0 END, ok, note, nothing "
        "FROM {s}.seen WHERE note IS NOT NULL",
    ) == [
        (
            42,
            Decimal("12.5000000001"),
            "2026-11-30",
            1,
            True,
            "it's ? text; DROP TABLE seen; -- \u00e9",
            None,
        )
    ]
    assert _sql(cfg, "SELECT n FROM {s}.seen WHERE note IS NULL") == [(43,)]


def test_run_sql_refuses_a_parameter_it_was_given_no_value_for(cfg):
    dest = _sql_dest(cfg)
    try:
        with pytest.raises(PipelineConfigError, match="params.n"):
            dest.run_sql("SELECT {{ params.n }}")
    finally:
        dest.close()


def test_run_sql_whose_later_statement_fails_leaves_nothing(cfg):
    # SQL Server carries on past a failed statement in a batch: the error is met only when its
    # result is read, and the whole transaction is rolled back then.
    _sql(cfg, "CREATE TABLE {s}.orders (id int PRIMARY KEY)")
    dest = _sql_dest(cfg)
    batch = "INSERT INTO {s}.orders VALUES (1); INSERT INTO {s}.orders VALUES (1); INSERT INTO {s}.orders VALUES (2)"
    try:
        with pytest.raises(PipelineConfigError, match="PRIMARY KEY"):
            dest.run_sql(batch.replace("{s}", cfg["schema"]))
        with pytest.raises(PipelineConfigError, match="Invalid object name"):
            dest.run_sql("SELECT * FROM {s}.nowhere".replace("{s}", cfg["schema"]))
        assert dest.run_sql("INSERT INTO {s}.orders VALUES (3)".replace("{s}", cfg["schema"])) == 1
    finally:
        dest.close()
    assert _sql(cfg, "SELECT id FROM {s}.orders") == [(3,)]


def test_a_run_whose_copies_are_quick_sends_larger_ones_and_one_whose_are_slow_smaller():
    from ferryman.connectors.destinations import azure_sql
    from ferryman.connectors.destinations.azure_sql import _Stage

    stage = _Stage()
    assert stage.chars == azure_sql._STAGE_CHARS
    stage.fit(0.1, True)
    assert stage.chars == 2 * azure_sql._STAGE_CHARS
    stage.fit(5, True)
    assert stage.chars == 2 * azure_sql._STAGE_CHARS
    stage.fit(11, True)
    stage.fit(None, True)
    assert stage.chars == azure_sql._STAGE_CHARS // 2
    for _ in range(10):
        stage.fit(None, True)
    assert stage.chars == azure_sql._LEAST_STAGE_CHARS
    for _ in range(10):
        stage.fit(0.1, True)
    assert stage.chars == azure_sql._MOST_STAGE_CHARS


def test_a_copy_short_of_a_copys_size_never_makes_the_next_larger_and_a_slow_one_still_makes_it_smaller():
    # A write's last copy is quick because it is small: counted as quick, it doubled the size
    # the slow copy before it had just halved, on every write of a run.
    from ferryman.connectors.destinations import azure_sql
    from ferryman.connectors.destinations.azure_sql import _Stage

    stage = _Stage()
    stage.fit(0.1, False)
    assert stage.chars == azure_sql._STAGE_CHARS
    stage.fit(11, False)
    assert stage.chars == azure_sql._STAGE_CHARS // 2
    stage.fit(None, False)
    assert stage.chars == azure_sql._STAGE_CHARS // 4


def _sizes(chars, rows):
    # The rows of each batch a write of `rows` records is cut into at a copy's size of `chars`,
    # and whether each reached it. A row of {"id": n} is counted as 49: 8 for its value, 1 for
    # its column and 40.
    from ferryman.connectors.destinations.azure_sql import AzureSqlDestination, _Stage, _staged

    stage = _Stage(columns=[_staged("id", "int", None, 6)], chars=chars)
    dest = AzureSqlDestination()
    cut = [(batch.num_rows, full) for batch, full in dest._batches(stage, iter(_rec({"id": i}) for i in range(rows)))]
    assert stage.seq == rows
    return cut


def test_a_writes_last_rows_go_with_the_copy_before_them_when_they_are_few():
    # 20 rows reach the size. Under a quarter of it more (5 rows) is no copy of its own.
    assert _sizes(980, 24) == [(24, True)]
    assert _sizes(980, 25) == [(20, True), (5, False)]
    assert _sizes(980, 44) == [(20, True), (24, True)]
    assert _sizes(980, 45) == [(20, True), (20, True), (5, False)]
    assert _sizes(980, 19) == [(19, False)]
    assert _sizes(980, 20) == [(20, True)]
    assert _sizes(980, 0) == []


def test_rows_held_back_for_a_tail_are_staged_once_and_in_order(cfg, monkeypatch):
    from ferryman.connectors.destinations import azure_sql

    monkeypatch.setattr(azure_sql, "_STAGE_CHARS", 1000)
    monkeypatch.setattr(azure_sql, "_MOST_STAGE_CHARS", 1000)
    dest = _dest(cfg)
    writes = _counting_batches(dest, monkeypatch)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, iter(_rec({"id": i, "name": f"n{i:03}"}) for i in range(107)))
        staged = _sql(cfg, f"SELECT id, name, _dr_seq FROM {{s}}.{STAGING} ORDER BY _dr_seq")
    finally:
        dest.close()
    assert len(writes[0]) > 2 and sum(writes[0]) == 107
    assert staged == [(i, f"n{i:03}", i + 1) for i in range(107)]


@pytest.mark.parametrize("other", ["ADA", "ada "])
def test_two_keys_an_existing_tables_collation_takes_for_one_stop_the_run(cfg, other):
    _sql(
        cfg,
        "CREATE TABLE {s}.users (id nvarchar(450) COLLATE Latin1_General_CI_AS NOT NULL PRIMARY KEY, name nvarchar(50), "
        "_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET(), _deleted_at datetimeoffset(6))",
    )
    schema = SourceSchema(stream="users", columns={"id": "text", "name": "text"})
    rows = [_rec({"id": "ada", "name": "one"}), _rec({"id": other, "name": "two"})]
    if other == "ada ":
        _load(cfg, rows, schema=schema)
        assert _users(cfg) == [("ada ", "two")]
        return
    with pytest.raises(PipelineConfigError, match="differ only in case or accents") as refused:
        _load(cfg, rows, schema=schema)
    assert "ada" not in str(refused.value).lower().replace(cfg["schema"], "")
    assert _users(cfg) == []


def test_a_key_changed_to_another_case_of_itself_is_not_two_keys(cfg):
    _sql(
        cfg,
        "CREATE TABLE {s}.users (id nvarchar(450) COLLATE Latin1_General_CI_AS NOT NULL PRIMARY KEY, name nvarchar(50), "
        "_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET(), _deleted_at datetimeoffset(6))",
    )
    schema = SourceSchema(stream="users", columns={"id": "text", "name": "text"})
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", schema, PK)
        dest.write_staging(
            STAGING,
            [
                _rec({"id": "ada", "name": "one"}, Operation.INSERT),
                _rec({"id": "ada", "name": None}, Operation.DELETE),
                _rec({"id": "ADA", "name": "one"}, Operation.INSERT),
            ],
        )
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert [name for _, name in _users(cfg)] == ["one"]


_IGNORES_CASE = (
    "CREATE TABLE {s}.users (id nvarchar(450) COLLATE Latin1_General_CI_AS NOT NULL PRIMARY KEY, name nvarchar(50), "
    "_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET(), _deleted_at datetimeoffset(6))"
)
_TEXT_KEY = SourceSchema(stream="users", columns={"id": "text", "name": "text"})


def _change(cfg, events, delete_strategy=DeleteStrategy.HARD_DELETE, **kwargs):
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", _TEXT_KEY, PK)
        dest.write_staging(STAGING, [_rec({"id": k, "name": v}, op) for op, k, v in events])
        return dest.apply_changes(STAGING, "users", PK, delete_strategy, **kwargs)
    finally:
        dest.close()


@pytest.mark.parametrize("mode", [WriteMode.MERGE, WriteMode.APPEND])
def test_a_key_the_table_holds_in_another_case_stops_a_later_run(cfg, mode):
    _sql(cfg, _IGNORES_CASE)
    _load(cfg, [_rec({"id": "ada", "name": "one"})], schema=_TEXT_KEY)
    with pytest.raises(PipelineConfigError, match="already in the destination table") as refused:
        _load(cfg, [_rec({"id": "ADA", "name": "two"})], schema=_TEXT_KEY, write_mode=mode)
    assert "ada" not in str(refused.value).lower().replace(cfg["schema"], "")
    assert _users(cfg) == [("ada", "one")]
    # The same spelling, or one apart only by spaces at its end, is that row.
    _load(cfg, [_rec({"id": "ada ", "name": "three"})], schema=_TEXT_KEY)
    assert [name for _, name in _users(cfg)] == ["three"]


def test_a_full_read_that_removes_rows_takes_a_keys_new_spelling(cfg):
    # The source has ADA and no ada any more: the row is written again, its key too, or the next
    # run would find the old spelling still there.
    _sql(cfg, _IGNORES_CASE)
    _load(cfg, [_rec({"id": "ada", "name": "one"})], schema=_TEXT_KEY)
    _load(cfg, [_rec({"id": "ADA", "name": "one"})], schema=_TEXT_KEY, delete=DeleteStrategy.HARD_DELETE)
    assert _users(cfg) == [("ADA", "one")]
    _load(cfg, [_rec({"id": "ADA", "name": "two"})], schema=_TEXT_KEY)
    assert _users(cfg) == [("ADA", "two")]


def test_a_change_to_a_key_the_table_holds_in_another_case(cfg):
    _sql(cfg, _IGNORES_CASE)
    _change(cfg, [(Operation.INSERT, "ada", "one")])
    for event in ((Operation.INSERT, "ADA", "two"), (Operation.DELETE, "ADA", None)):
        with pytest.raises(PipelineConfigError, match="already in the destination table"):
            _change(cfg, [event])
    assert _users(cfg) == [("ada", "one")]
    # A delete of the other spelling after a change to this one is of another row, in the table or not.
    for kept in ("ada", "bo"):
        with pytest.raises(PipelineConfigError, match="differ only in case or accents"):
            _change(cfg, [(Operation.UPDATE, kept, "two"), (Operation.DELETE, kept.upper(), None)])
    assert _users(cfg) == [("ada", "one")]
    # A key changed to another case of itself, its old spelling's delete in the batch.
    _change(cfg, [(Operation.DELETE, "ada", None), (Operation.INSERT, "ADA", "two")])
    assert _users(cfg) == [("ADA", "two")]
    # One marked deleted has given its key up.
    _change(cfg, [(Operation.DELETE, "ADA", None)], DeleteStrategy.SOFT_DELETE)
    _change(cfg, [(Operation.INSERT, "ada", "three")], DeleteStrategy.SOFT_DELETE)
    assert _users(cfg) == [("ada", "three")]
    # A snapshot has every row the source has.
    _change(cfg, [(Operation.INSERT, "Ada", "four")], full_snapshot=True)
    assert _users(cfg) == [("Ada", "four")]


def test_a_column_the_table_has_in_another_case_is_the_sources(cfg):
    _sql(
        cfg,
        "CREATE TABLE {s}.users (ID int NOT NULL CONSTRAINT {s}_key PRIMARY KEY, Name nvarchar(50) NOT NULL, "
        "_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET(), _deleted_at datetimeoffset(6))",
    )
    for name in ("Ada", "Bo"):
        _, changes = _load(cfg, [_rec({"id": 1, "name": name})])
        assert _users(cfg) == [(1, name)]
        assert changes.not_in_source == []
    assert [c for (c,) in _sql(cfg, "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('{s}.users')")] == [
        "ID",
        "Name",
        "_extracted_at",
        "_deleted_at",
    ]
    assert _sql(cfg, "SELECT name FROM sys.key_constraints WHERE parent_object_id = OBJECT_ID('{s}.users')") == [
        (f"{cfg['schema']}_key",)
    ]


def test_two_source_columns_the_database_takes_for_one_name_are_refused(cfg):
    schema = SourceSchema(stream="users", columns={"id": "integer", "name": "text", "Name": "text"})
    with pytest.raises(PipelineConfigError, match=r"differ only in case \(name, Name\)"):
        _load(cfg, [], schema=schema)


def test_an_identity_key_takes_the_sources_values(cfg):
    _sql(
        cfg,
        "CREATE TABLE {s}.users (id int IDENTITY(1, 1) NOT NULL PRIMARY KEY, name nvarchar(50), "
        "_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET(), _deleted_at datetimeoffset(6))",
    )
    _load(cfg, [_rec({"id": 7, "name": "Ada"}), _rec({"id": 9, "name": "Bo"})])
    _load(cfg, [_rec({"id": 9, "name": "Bob"}), _rec({"id": 11, "name": "Cy"})])
    assert _users(cfg) == [(7, "Ada"), (9, "Bob"), (11, "Cy")]
    dest = _dest(cfg)
    try:
        dest.prepare_staging_table(STAGING, "users", SCHEMA, PK)
        dest.write_staging(STAGING, [_rec({"id": 20, "name": "Di"}, Operation.INSERT)])
        dest.apply_changes(STAGING, "users", PK, DeleteStrategy.HARD_DELETE)
    finally:
        dest.close()
    assert (20, "Di") in _users(cfg)


def test_an_identity_outside_the_key_is_refused_when_copied_and_left_alone_when_not(cfg):
    _sql(
        cfg,
        "CREATE TABLE {s}.users (id int NOT NULL PRIMARY KEY, name nvarchar(50), n int IDENTITY(1, 1) NOT NULL, "
        "_extracted_at datetimeoffset(6) NOT NULL DEFAULT SYSDATETIMEOFFSET(), _deleted_at datetimeoffset(6))",
    )
    _load(cfg, [_rec({"id": 7, "name": "Ada"})])
    assert _sql(cfg, "SELECT id, name, n FROM {s}.users") == [(7, "Ada", 1)]
    schema = SourceSchema(stream="users", columns={**SCHEMA.columns, "n": "integer"})
    with pytest.raises(PipelineConfigError, match="n is an identity column"):
        _load(cfg, [_rec({"id": 7, "name": "Ada", "n": 4})], schema=schema)


def test_a_disabled_unique_index_is_not_the_keys(cfg):
    _load(cfg, [_rec({"id": 1, "name": "Ada"})])
    ((name,),) = _sql(cfg, "SELECT name FROM sys.key_constraints WHERE parent_object_id = OBJECT_ID('{s}.users')")
    _sql(cfg, f"ALTER TABLE {{s}}.users DROP CONSTRAINT {name}")
    index = _unique_index_name("users")
    _sql(cfg, f"CREATE UNIQUE INDEX [{index}] ON {{s}}.users (id)")
    _sql(cfg, f"ALTER INDEX [{index}] ON {{s}}.users DISABLE")
    _load(cfg, [_rec({"id": 1, "name": "Bo"})])
    assert _users(cfg) == [(1, "Bo")]
    assert _sql(
        cfg, "SELECT is_disabled FROM sys.indexes WHERE object_id = OBJECT_ID('{s}.users') AND index_id > 0"
    ) == [(False,)]
