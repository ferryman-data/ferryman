from datetime import datetime, time, timedelta, timezone

import pytest

from ferryman.connectors.base import exact_text
from ferryman.connectors.sources.azure_sql import (
    AzureSqlSource,
    _after,
    _build_changes_query,
    _build_extract_query,
    _build_page_query,
    _capped_page_filter,
    _cursor_page_filter,
    _cursor_param,
    _exact_value,
    _key_cast,
    _read_columns,
    _sqlserver_to_pg_type,
)
from ferryman.connectors.sqlserver import _build_connection_string
from ferryman.enums import Operation, ReadStrategy
from tests.made import claimed_run
from tests.reads import read_of


def test_registered_name():
    assert AzureSqlSource.name == "azuresql"


def test_supported_strategies():
    assert AzureSqlSource.supported_strategies == [
        ReadStrategy.FULL_LOAD,
        ReadStrategy.INCREMENTAL,
        ReadStrategy.CHANGE_TRACKING,
    ]


def test_changes_query_joins_each_change_to_the_rows_current_values():
    assert _build_changes_query(
        "dbo", "o]rders", ["id", "line"], [("id", "int"), ("line", "int"), ("g", "geography")]
    ) == (
        "SELECT ct.SYS_CHANGE_OPERATION, ct.[id], ct.[line], CASE WHEN t.[id] IS NULL THEN 0 ELSE 1 END, "
        "t.[id], t.[line], t.[g].ToString() AS [g] "
        "FROM CHANGETABLE(CHANGES [dbo].[o]]rders], ?) AS ct LEFT JOIN [dbo].[o]]rders] AS t "
        "ON t.[id] = ct.[id] AND t.[line] = ct.[line] "
        "ORDER BY ct.SYS_CHANGE_VERSION, CASE WHEN ct.SYS_CHANGE_OPERATION = 'D' THEN 0 ELSE 1 END"
    )


@pytest.mark.parametrize(
    "data_type,length,precision,scale,expected",
    [
        ("int", None, 10, 0, "integer"),
        ("bigint", None, 19, 0, "bigint"),
        ("smallint", None, 5, 0, "smallint"),
        ("tinyint", None, 3, 0, "smallint"),
        ("bit", None, None, None, "boolean"),
        ("decimal", None, 10, 2, "numeric(10,2)"),
        ("numeric", None, 18, 0, "numeric(18,0)"),
        ("money", None, 19, 4, "numeric(19,4)"),
        ("smallmoney", None, 10, 4, "numeric(10,4)"),
        ("float", None, 53, None, "double precision"),
        ("real", None, 24, None, "real"),
        ("varchar", 50, None, None, "character varying(50)"),
        ("nvarchar", 100, None, None, "character varying(100)"),
        ("nvarchar", -1, None, None, "text"),  # nvarchar(max)
        ("varchar", -1, None, None, "text"),
        ("char", 10, None, None, "character(10)"),
        ("nchar", 5, None, None, "character(5)"),
        ("text", None, None, None, "text"),
        ("ntext", None, None, None, "text"),
        ("date", None, None, None, "date"),
        ("datetime", None, None, None, "timestamp without time zone"),
        ("datetime2", None, None, None, "timestamp without time zone"),
        ("smalldatetime", None, None, None, "timestamp without time zone"),
        ("datetimeoffset", None, None, None, "timestamp with time zone"),
        ("time", None, None, None, "time without time zone"),
        ("uniqueidentifier", None, None, None, "uuid"),
        ("varbinary", -1, None, None, "bytea"),
        ("binary", 16, None, None, "bytea"),
        ("image", None, None, None, "bytea"),
        ("xml", None, None, None, "text"),
        ("geography", None, None, None, "text"),  # selected as .ToString()
        ("geometry", None, None, None, "text"),
        ("hierarchyid", None, None, None, "text"),
        # L-14: rowversion (reported as "timestamp", unrelated to datetime) is binary(8).
        ("timestamp", None, None, None, "bytea"),
        ("rowversion", None, None, None, "bytea"),
    ],
)
def test_type_mapping(data_type, length, precision, scale, expected):
    assert _sqlserver_to_pg_type(data_type, length, precision, scale) == expected


@pytest.mark.parametrize(
    ("data_type", "expected"),
    [
        ("datetime2", "timestamp(7) without time zone"),
        ("datetimeoffset", "timestamp(7) with time zone"),
        ("time", "time(7) without time zone"),
    ],
)
def test_seven_fractional_digits_are_named(data_type, expected):
    # Six or fewer stay unnamed, so no destination column made before #264 changes.
    assert _sqlserver_to_pg_type(data_type, None, None, None, 7) == expected
    assert "(" not in _sqlserver_to_pg_type(data_type, None, None, None, 6)
    assert _sqlserver_to_pg_type("datetime", None, None, None, 3) == "timestamp without time zone"


@pytest.mark.parametrize(
    ("text", "iso", "python"),
    [
        ("2024-01-02 03:04:05.1234567", "2024-01-02T03:04:05.1234567", datetime(2024, 1, 2, 3, 4, 5, 123456)),
        ("0001-01-01 00:00:00.9999999", "0001-01-01T00:00:00.9999999", datetime(1, 1, 1, 0, 0, 0, 999999)),
        (
            "2024-01-02 03:04:05.1234567 -05:30",
            "2024-01-02T03:04:05.1234567-05:30",
            datetime(2024, 1, 2, 3, 4, 5, 123456, timezone(-timedelta(hours=5, minutes=30))),
        ),
        ("23:59:59.9999999", "23:59:59.9999999", time(23, 59, 59, 999999)),
    ],
)
def test_an_exact_value_keeps_seven_digits_and_cuts_the_python_value(text, iso, python):
    # Cut, never rounded: .9999999 would round into the next second, or day.
    value = _exact_value(text)
    assert value == python
    assert value.text == iso
    assert exact_text(value, 7) == iso
    assert exact_text(value, 6) == python.isoformat()


def test_an_exact_value_refuses_a_form_style_121_never_gives():
    with pytest.raises(RuntimeError, match="style 121"):
        _exact_value("2024-01-02T03:04:05")


def test_a_seven_digit_column_is_selected_as_text():
    described = [("t", "datetime2", None, None, None, 7, None), ("u", "datetime2", None, None, None, 3, None)]
    columns = _read_columns(described)
    assert columns == [("t", "datetime2(7)"), ("u", "datetime2")]
    assert _build_extract_query("dbo", "x", None, False, columns=columns) == (
        "SELECT CONVERT(nvarchar(40), [t], 121) AS [t], [u] FROM [dbo].[x]"
    )


def test_type_mapping_is_case_insensitive():
    assert _sqlserver_to_pg_type("INT", None, 10, 0) == "integer"
    assert _sqlserver_to_pg_type("NVarChar", 20, None, None) == "character varying(20)"


def test_decimal_without_precision_falls_back_to_bare_numeric():
    assert _sqlserver_to_pg_type("decimal", None, None, None) == "numeric"


def test_config_schema_restricts_odbc_driver():
    from ferryman.connectors.validation import validate_connector_config
    from ferryman.errors import PipelineConfigError

    config = {"server": "h", "database": "db", "user": "u", "odbc_driver": "/tmp/evil.so"}
    with pytest.raises(PipelineConfigError):
        validate_connector_config(AzureSqlSource(), config)
    validate_connector_config(AzureSqlSource(), {**config, "odbc_driver": "ODBC Driver 17 for SQL Server"})


class _FakePyodbc:
    pooling = True

    def __init__(self):
        self.calls = []

    def connect(self, connection_string, **kwargs):
        self.calls.append((connection_string, kwargs, self.pooling))
        conn = type("Conn", (), {"add_output_converter": lambda *a: None})()
        return conn


@pytest.mark.parametrize("token", [None, "the-token"])
def test_connect_hands_the_token_to_the_driver_with_pooling_off(monkeypatch, token):
    import sys

    from ferryman.connectors.sources import azure_sql
    from ferryman.connectors.sqlserver import _access_token

    fake = _FakePyodbc()
    monkeypatch.setitem(sys.modules, "pyodbc", fake)
    monkeypatch.setattr(azure_sql, "check_endpoint", lambda host, port: None)
    src = AzureSqlSource()
    src.cloud_token = token
    config = {"server": "prod.database.windows.net", "database": "app"}
    src.connect(config if token else {**config, "user": "sa", "password": "p"})
    connection_string, kwargs, pooling = fake.calls[0]
    # Off before the connect: unixODBC's pool doesn't tell tokens apart.
    assert pooling is False
    if token:
        assert kwargs["attrs_before"] == {1256: _access_token("the-token")}
        assert "UID=" not in connection_string
    else:
        assert "attrs_before" not in kwargs
        assert "UID={sa};PWD={p};" in connection_string


def test_extract_query_full_load():
    assert _build_extract_query("dbo", "users", None, False) == "SELECT * FROM [dbo].[users]"


def test_extract_query_incremental_inclusive():
    assert (
        _build_extract_query("dbo", "events", "updated_at", True)
        == "SELECT * FROM [dbo].[events] WHERE ([updated_at] >= ? OR [updated_at] IS NULL)"
    )


def test_extract_query_incremental_exclusive():
    assert (
        _build_extract_query("dbo", "events", "updated_at", False)
        == "SELECT * FROM [dbo].[events] WHERE ([updated_at] > ? OR [updated_at] IS NULL)"
    )


def test_extract_query_casts_sql_variant_columns_to_text():
    # M-10: pyodbc can't read sql_variant (ODBC type -150) at all.
    q = _build_extract_query("dbo", "t", "v", True, columns=[("id", "int"), ("v", "sql_variant"), ("x]y", "int")])
    assert q == (
        "SELECT [id], CAST([v] AS nvarchar(4000)) AS [v], [x]]y] FROM [dbo].[t] WHERE ([v] >= ? OR [v] IS NULL)"
    )


def test_extract_query_reads_clr_types_as_their_string_form():
    # L-14: pyodbc returns hierarchyid/geography/geometry as raw bytes, which were stored
    # as '\x..' text (hierarchyid /1/ became \x58).
    q = _build_extract_query(
        "dbo",
        "t",
        None,
        False,
        columns=[("id", "int"), ("h", "hierarchyid"), ("g", "geography"), ("m", "geometry")],
    )
    assert q == ("SELECT [id], [h].ToString() AS [h], [g].ToString() AS [g], [m].ToString() AS [m] FROM [dbo].[t]")


@pytest.mark.parametrize("dtype", ["timestamp", "rowversion", "binary", "varbinary"])
def test_binary_watermark_binds_as_bytes(dtype):
    # Bound as a string, SQL Server refuses to compare it with a binary column.
    assert _cursor_param("\\x000007d3", dtype) == b"\x00\x00\x07\xd3"


def test_non_binary_watermark_is_left_alone():
    assert _cursor_param("\\x00", "nvarchar") == "\\x00"


def test_extract_query_keeps_select_star_without_columns():
    assert _build_extract_query("dbo", "t", None, False) == "SELECT * FROM [dbo].[t]"


def test_extract_query_escapes_bracket_in_identifier():
    assert _build_extract_query("dbo", "we]ird", None, False) == "SELECT * FROM [dbo].[we]]ird]"


@pytest.mark.parametrize(
    "dtype, char_len, precision, scale, dt_precision, collation, expected",
    [
        ("int", None, 10, 0, None, None, "CAST(? AS int)"),
        ("bigint", None, 19, 0, None, None, "CAST(? AS bigint)"),
        ("uniqueidentifier", None, None, None, None, None, "CAST(? AS uniqueidentifier)"),
        ("decimal", None, 18, 2, None, None, "CAST(? AS decimal(18,2))"),
        ("datetime", None, None, None, 3, None, "CAST(? AS datetime)"),
        ("datetime2", None, None, None, 7, None, "CAST(? AS datetime2(7))"),
        ("datetimeoffset", None, None, None, 3, None, "CAST(? AS datetimeoffset(3))"),
        ("binary", 16, None, None, None, None, "CAST(? AS binary(16))"),
        # rowversion, a common INCREMENTAL cursor; INFORMATION_SCHEMA calls it "timestamp".
        ("timestamp", None, None, None, None, None, "CAST(? AS binary(8))"),
        ("rowversion", None, None, None, None, None, "CAST(? AS binary(8))"),
        ("varchar", 20, None, None, None, "Greek_CI_AS", "CAST(? COLLATE Greek_CI_AS AS varchar(20))"),
        (
            "NVARCHAR",
            50,
            None,
            None,
            None,
            "Latin1_General_CI_AS",
            "CAST(? COLLATE Latin1_General_CI_AS AS nvarchar(50))",
        ),
    ],
)
def test_key_cast_compares_as_the_columns_own_type(
    dtype, char_len, precision, scale, dt_precision, collation, expected
):
    assert _key_cast(dtype, char_len, precision, scale, dt_precision, collation) == expected


@pytest.mark.parametrize(
    "dtype, char_len",
    [
        ("float", None),
        ("real", None),
        ("sql_variant", None),
        ("hierarchyid", None),
        ("varchar", -1),
    ],
)
def test_key_cast_refuses_columns_it_cannot_page_on(dtype, char_len):
    assert _key_cast(dtype, char_len, None, None, None, None) is None


_ID = ("id", "int", "CAST(? AS int)")
_V = ("v", "int", "CAST(? AS int)")


def test_page_query_first_page():
    assert _build_page_query("dbo", "t", [_ID], None) == (
        "SELECT TOP (?) *, [id] FROM [dbo].[t] AS src ORDER BY src.[id]"
    )


def test_page_query_continues_past_the_last_key():
    where, params = _after([_ID], [5])
    assert (where, params) == ("([id] > CAST(? AS int))", [5])
    assert _build_page_query("dbo", "t", [_ID], where) == (
        "SELECT TOP (?) *, [id] FROM [dbo].[t] AS src WHERE ([id] > CAST(? AS int)) ORDER BY src.[id]"
    )


def test_page_query_continues_past_a_composite_key():
    order = [("a", "int", "CAST(? AS int)"), ("b]", "datetime2", "CAST(? AS datetime2(7))")]
    where, params = _after(order, [1, "d"])
    assert params == [1, 1, 1, "d"]
    query = _build_page_query("dbo", "t", order, where, columns=[("a", "int"), ("v", "sql_variant")])
    assert query == (
        "SELECT TOP (?) [a], CAST([v] AS nvarchar(4000)) AS [v], "
        "[a], CONVERT(nvarchar(40), [b]]], 121) FROM [dbo].[t] AS src "
        "WHERE [a] >= CAST(? AS int) AND "
        "(([a] > CAST(? AS int)) OR ([a] = CAST(? AS int) AND [b]]] > CAST(? AS datetime2(7)))) "
        "ORDER BY src.[a], src.[b]]]"
    )


def test_a_cursor_read_starts_at_the_watermark_with_null_cursors():
    page_filter = _cursor_page_filter([_V, _ID], inclusive=True, watermark=20)
    assert page_filter(None) == ("([v] >= ? OR [v] IS NULL)", [20])


def test_a_cursor_read_past_a_null_cursor_finishes_the_nulls_then_takes_the_watermark():
    page_filter = _cursor_page_filter([_V, _ID], inclusive=False, watermark=20)
    assert page_filter([None, 7]) == ("(([v] IS NULL AND ([id] > CAST(? AS int))) OR [v] > ?)", [7, 20])


def test_a_cursor_read_past_a_cursor_value_runs_in_cursor_then_key_order():
    page_filter = _cursor_page_filter([_V, _ID], inclusive=True, watermark=20)
    assert page_filter([30, 7]) == (
        "[v] >= CAST(? AS int) AND (([v] > CAST(? AS int)) OR ([v] = CAST(? AS int) AND [id] > CAST(? AS int)))",
        [30, 30, 30, 7],
    )


def test_a_capped_read_with_no_watermark_starts_at_the_null_cursors():
    page_filter = _capped_page_filter([_V, _ID], inclusive=True, watermark=None)
    assert page_filter(None) == (None, [])
    assert page_filter([None, 7]) == ("(([v] IS NULL AND ([id] > CAST(? AS int))) OR [v] IS NOT NULL)", [7])
    assert page_filter([30, 7]) == (
        "[v] >= CAST(? AS int) AND (([v] > CAST(? AS int)) OR ([v] = CAST(? AS int) AND [id] > CAST(? AS int)))",
        [30, 30, 30, 7],
    )


def test_a_capped_read_with_a_watermark_pages_as_a_cursor_read():
    capped = _capped_page_filter([_V, _ID], inclusive=False, watermark=20)
    plain = _cursor_page_filter([_V, _ID], inclusive=False, watermark=20)
    for last in (None, [None, 7], [30, 7]):
        assert capped(last) == plain(last)


def test_page_size_is_bounded_in_the_config_schema():
    prop = AzureSqlSource.config_schema["properties"]["page_size"]
    assert (prop["type"], prop["minimum"], prop["maximum"]) == ("integer", 1, 1_000_000)


# --- Integration tests: real SQL Server container. Skip without pyodbc + Docker.
# Not run in the macOS dev env (no ODBC driver); verified in the worker image / CI.


def _mssql_exec(config, *statements):
    import pyodbc

    conn = pyodbc.connect(_build_connection_string(config), autocommit=True)
    cur = conn.cursor()
    for stmt in statements:
        cur.execute(stmt)
    cur.close()
    conn.close()


def _mssql_query(config, query, *params):
    import pyodbc

    conn = pyodbc.connect(_build_connection_string(config), autocommit=True)
    try:
        return [tuple(row) for row in conn.cursor().execute(query, *params).fetchall()]
    finally:
        conn.close()


def test_the_driver_takes_the_token_to_the_server(mssql_config):
    # SQL Server outside Azure has no Entra to check a token against, so the sign-in fails, but
    # at the server ("[SQL Server]" in the message): a token the driver couldn't read, or UID and
    # PWD beside it, would fail in the driver before reaching it.
    import pyodbc

    src = AzureSqlSource()
    src.cloud_token = "eyJ0eXAiOiJKV1QifQ.not-a-real-token.signature"
    config = {k: v for k, v in mssql_config.items() if k not in ("user", "password")}
    with pytest.raises(pyodbc.Error) as exc:
        src.connect(config)
    assert "[SQL Server]" in str(exc.value), str(exc.value)


def test_discover_maps_sqlserver_types(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.things",
        "CREATE TABLE dbo.things ("
        "id int NOT NULL PRIMARY KEY, name nvarchar(50) NOT NULL, active bit, "
        "price decimal(10,2), created datetime2, uid uniqueidentifier, note nvarchar(max))",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        schema = src.discover("things")
    finally:
        src.close()
    assert schema.columns == {
        "id": "integer",
        "name": "character varying(50)",
        "active": "boolean",
        "price": "numeric(10,2)",
        # datetime2's default precision is 7, which is named (#264).
        "created": "timestamp(7) without time zone",
        "uid": "uuid",
        "note": "text",
    }
    assert schema.not_null == {"id", "name"}


def test_extract_full_load(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.users",
        "CREATE TABLE dbo.users (id int PRIMARY KEY, name nvarchar(50))",
        "INSERT INTO dbo.users VALUES (1, 'Alice'), (2, 'Bob')",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        rows = list(src.extract("users", None))
    finally:
        src.close()
    assert {r.data["id"]: r.data["name"] for r in rows} == {1: "Alice", 2: "Bob"}
    assert all(r.operation is None for r in rows)


def test_extract_incremental(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.events",
        "CREATE TABLE dbo.events (id int PRIMARY KEY, v int)",
        "INSERT INTO dbo.events VALUES (1, 10), (2, 20), (3, 30)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        inclusive = list(src.extract("events", read_of({"cursor_column": "v", "cursor_value": 20, "inclusive": True})))
        exclusive = list(src.extract("events", read_of({"cursor_column": "v", "cursor_value": 20, "inclusive": False})))
    finally:
        src.close()
    assert sorted(r.data["v"] for r in inclusive) == [20, 30]
    assert sorted(r.data["v"] for r in exclusive) == [30]


def _extract_paged(config, stream, page_size, state=None):
    src = AzureSqlSource()
    src.connect({**config, "page_size": page_size})
    try:
        return [r.data for r in src.extract(stream, read_of(state))]
    finally:
        src.close()


@pytest.mark.parametrize(
    "key_ddl, values",
    [
        ("k int", [str(i) for i in range(1, 11)]),
        # A Greek key in a Latin1 database: compared through the database's code page it read
        # as '???' and sorted below every row.
        ("k varchar(10) COLLATE Greek_CI_AS", ["N'α'", "N'β'", "N'γ'", "N'δ'", "N'ε'", "N'ω'", "N'αα'"]),
        ("k datetime", [f"'2026-01-01T00:00:00.{ms:03d}'" for ms in (0, 3, 7, 10, 13, 17, 20)]),
        # pyodbc reads these as microseconds; distinct only in the seventh digit, they were
        # one key to the pager.
        ("k datetime2(7)", [f"'2026-01-01T00:00:00.123456{d}'" for d in range(1, 8)] + ["'2026-01-01T00:00:01.5'"]),
        (
            "k datetimeoffset",
            [
                "'2026-01-01T00:00:00.0000001+05:00'",
                "'2026-01-01T00:00:00+00:00'",
                "'2026-01-01T00:00:00-05:00'",
                "'2026-01-01T00:00:01-05:00'",
            ],
        ),
        ("k time", ["'00:00:00.1234567'", "'00:00:00.1234568'", "'00:00:00.3'", "'12:00:00'"]),
        (
            "k uniqueidentifier",
            [f"'00000000-0000-0000-0000-{i:012d}'" for i in range(1, 6)]
            + ["'00000000-0000-0000-0001-000000000000'", "'01000000-0000-0000-0000-000000000000'"],
        ),
        ("k decimal(10,2)", ["1.10", "1.20", "2.00", "-3.50", "10.01"]),
    ],
)
def test_a_paged_read_returns_every_row_once(mssql_config, key_ddl, values):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.paged",
        f"CREATE TABLE dbo.paged ({key_ddl} NOT NULL PRIMARY KEY, n int)",
        *(f"INSERT INTO dbo.paged VALUES ({v}, {i})" for i, v in enumerate(values)),
    )
    for page_size in (1, 2, 3, len(values), 1000):
        rows = _extract_paged(mssql_config, "paged", page_size)
        assert sorted(r["n"] for r in rows) == list(range(len(values))), page_size


def test_a_composite_key_is_paged_in_key_order(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.paged",
        "CREATE TABLE dbo.paged (b int NOT NULL, a nvarchar(5) NOT NULL, n int, "
        "CONSTRAINT pk_paged PRIMARY KEY (a, b))",
        "INSERT INTO dbo.paged VALUES (1, 'x', 0), (2, 'x', 1), (3, 'x', 2), (1, 'y', 3), "
        "(2, 'y', 4), (1, 'z', 5), (9, 'a', 6)",
    )
    for page_size in (1, 2, 4, 1000):
        rows = _extract_paged(mssql_config, "paged", page_size)
        assert [r["n"] for r in rows] == [6, 0, 1, 2, 3, 4, 5], page_size


def test_a_table_without_a_usable_key_is_read_in_one_query(mssql_config, mocker):
    log = mocker.patch("ferryman.connectors.sources.azure_sql.log")
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.heap",
        "CREATE TABLE dbo.heap (id int, n int)",
        "INSERT INTO dbo.heap VALUES (1, 0), (2, 1), (3, 2)",
    )
    rows = _extract_paged(mssql_config, "heap", 1)
    assert sorted(r["n"] for r in rows) == [0, 1, 2]
    log.warning.assert_called_once()


def test_a_first_incremental_run_is_paged_on_the_key(mssql_config, mocker):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.paged",
        "CREATE TABLE dbo.paged (id int NOT NULL PRIMARY KEY, v int)",
        "INSERT INTO dbo.paged VALUES (1, 10), (2, NULL), (3, 30), (4, 40)",
    )
    pages = mocker.spy(AzureSqlSource, "_extract_pages")
    rows = _extract_paged(mssql_config, "paged", 1, {"cursor_column": "v", "cursor_value": None, "inclusive": True})
    assert sorted(r["id"] for r in rows) == [1, 2, 3, 4]
    assert pages.call_count == 1


def test_a_watermark_read_without_an_index_on_the_cursor_is_one_query(mssql_config, mocker):
    # Paged without the index, every page scanned and sorted the whole table.
    log = mocker.patch("ferryman.connectors.sources.azure_sql.log")
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.paged",
        "CREATE TABLE dbo.paged (id int NOT NULL PRIMARY KEY, v int)",
        "INSERT INTO dbo.paged VALUES (1, 10), (2, NULL), (3, 30), (4, 40)",
    )
    pages = mocker.spy(AzureSqlSource, "_extract_pages")
    rows = _extract_paged(mssql_config, "paged", 1, {"cursor_column": "v", "cursor_value": 30, "inclusive": True})
    assert sorted(r["id"] for r in rows) == [2, 3, 4]
    assert pages.call_count == 0
    log.warning.assert_called_once()


@pytest.mark.parametrize(
    "ddl, ordered",
    [
        # A non-unique nonclustered index carries the clustered primary key after its own keys.
        (["CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY, v int)", "CREATE INDEX ix_v ON dbo.ix (v)"], True),
        (
            [
                "CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY NONCLUSTERED, v int)",
                "CREATE INDEX ix_v ON dbo.ix (v, id)",
            ],
            True,
        ),
        (
            [
                "CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY CLUSTERED, v int)",
                "CREATE INDEX ix_v ON dbo.ix (v, id) WHERE v > 0",
            ],
            False,
        ),
        # On a heap the nonclustered index carries a row id, not the primary key.
        (
            [
                "CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY NONCLUSTERED, v int)",
                "CREATE INDEX ix_v ON dbo.ix (v)",
            ],
            False,
        ),
        # A unique index keeps the clustered key out of its key columns.
        (["CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY, v int)", "CREATE UNIQUE INDEX ix_v ON dbo.ix (v)"], False),
        (
            [
                "CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY, v int)",
                "CREATE INDEX ix_v ON dbo.ix (v)",
                "ALTER INDEX ix_v ON dbo.ix DISABLE",
            ],
            False,
        ),
        (["CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY, v int)"], False),
        # Read backwards, an index in the one direction throughout has the order; a mixed one doesn't.
        (
            ["CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY, v int)", "CREATE INDEX ix_v ON dbo.ix (v DESC)"],
            False,
        ),
        (
            [
                "CREATE TABLE dbo.ix (id int NOT NULL PRIMARY KEY, v int)",
                "CREATE INDEX ix_v ON dbo.ix (v DESC, id DESC)",
            ],
            True,
        ),
    ],
)
def test_an_index_orders_by_cursor_then_key(mssql_config, ddl, ordered):
    _mssql_exec(mssql_config, "DROP TABLE IF EXISTS dbo.ix", *ddl)
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        assert src._has_index_ordered_by("dbo", "ix", ["v", "id"]) is ordered
    finally:
        src.close()


@pytest.mark.parametrize(
    "cursor_ddl, values, watermark",
    [
        # Ties on the cursor span pages; NULL cursors are read every run.
        ("v int", ["NULL", "NULL", "5", "20", "20", "20", "30", "NULL", "40", "20"], 20),
        (
            "v datetime2(7)",
            [
                "'2026-01-01T00:00:00.1234561'",
                "NULL",
                "'2026-01-01T00:00:00.1234567'",
                "'2026-01-01T00:00:00.1234567'",
                "'2026-01-01T00:00:00.1234565'",
                "'2025-01-01T00:00:00'",
            ],
            "2026-01-01T00:00:00.123456",
        ),
        (
            "v datetime",
            [
                "'2026-01-01T00:00:00.003'",
                "'2026-01-01T00:00:00.007'",
                "NULL",
                "'2026-01-01T00:00:00.007'",
                "'2025-01-01T00:00:00'",
            ],
            "2026-01-01T00:00:00.003000",
        ),
        # A datetime's .0066667 arrives as .007, which as a datetime2 is past the row it came from.
        (
            "v datetime",
            ["'2026-01-01T00:00:00.003'", "'2026-01-01T00:00:00.007'", "NULL", "'2026-01-01T00:00:00.010'"],
            "2026-01-01T00:00:00.007000",
        ),
    ],
)
@pytest.mark.parametrize("inclusive", [True, False])
def test_a_watermark_read_is_paged_on_cursor_then_key(mssql_config, mocker, cursor_ddl, values, watermark, inclusive):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.paged",
        f"CREATE TABLE dbo.paged (id int NOT NULL PRIMARY KEY, {cursor_ddl})",
        "CREATE INDEX ix_v ON dbo.paged (v)",
        *(f"INSERT INTO dbo.paged VALUES ({i}, {v})" for i, v in enumerate(values)),
    )
    state = {"cursor_column": "v", "cursor_value": watermark, "inclusive": inclusive}
    expected = sorted(
        id_
        for (id_,) in _mssql_query(
            mssql_config,
            f"SELECT id FROM dbo.paged WHERE v {'>=' if inclusive else '>'} CAST(? AS {cursor_ddl[2:]}) OR v IS NULL",
            _cursor_param(watermark, cursor_ddl.split()[1].split("(")[0]),
        )
    )
    pages = mocker.spy(AzureSqlSource, "_extract_pages")
    for page_size in (1, 2, 3, 1000):
        rows = _extract_paged(mssql_config, "paged", page_size, state)
        assert sorted(r["id"] for r in rows) == expected, page_size
    assert pages.call_count == 4


def test_a_watermark_read_on_a_composite_key_and_rowversion_cursor(mssql_config):
    from ferryman.worker.executor import _serialize_cursor

    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.paged",
        "CREATE TABLE dbo.paged (a nvarchar(5) NOT NULL, b int NOT NULL, rv rowversion, "
        "CONSTRAINT pk_paged PRIMARY KEY (a, b))",
        "CREATE INDEX ix_rv ON dbo.paged (rv)",
        "INSERT INTO dbo.paged (a, b) VALUES ('x', 1), ('x', 2), ('y', 1), ('z', 9)",
    )
    first = _extract_paged(mssql_config, "paged", 2)
    watermark = _serialize_cursor(max(r["rv"] for r in first))
    _mssql_exec(
        mssql_config,
        "UPDATE dbo.paged SET b = b WHERE a IN ('x', 'z')",
        "INSERT INTO dbo.paged (a, b) VALUES ('w', 3)",
    )
    state = {"cursor_column": "rv", "cursor_value": watermark, "inclusive": False}
    for page_size in (1, 2, 1000):
        rows = _extract_paged(mssql_config, "paged", page_size, state)
        assert sorted((r["a"], r["b"]) for r in rows) == [("w", 3), ("x", 1), ("x", 2), ("z", 9)]


def test_a_paused_paged_read_holds_no_lock_a_writer_waits_on(mssql_config):
    # The read pauses after each batch while the worker writes to the destination. A single
    # SELECT * paused there sat in ASYNC_NETWORK_IO holding a page lock just past what had
    # been consumed; an UPDATE of that page waited, and on a busy table one of the two was
    # chosen as a deadlock victim. A page is fetched whole before any row is handed over.
    import itertools

    import pyodbc

    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.wide",
        "CREATE TABLE dbo.wide (id int NOT NULL PRIMARY KEY, pad nchar(400))",
        "INSERT INTO dbo.wide SELECT TOP (20000) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)), N'x' "
        "FROM sys.all_columns a CROSS JOIN sys.all_columns b",
    )
    src = AzureSqlSource()
    src.connect({**mssql_config, "page_size": 5000})
    reader = src._conn.cursor().execute("SELECT @@SPID").fetchone()[0]
    rows = src.extract("wide", None)
    try:
        list(itertools.islice(rows, 1000))
        mon = pyodbc.connect(_build_connection_string(mssql_config), autocommit=True)
        try:
            cur = mon.cursor()
            locks = cur.execute(
                "SELECT resource_type FROM sys.dm_tran_locks "
                "WHERE request_session_id = ? AND resource_type NOT IN ('DATABASE', 'METADATA')",
                reader,
            ).fetchall()
            assert locks == []
            cur.execute("SET LOCK_TIMEOUT 2000")
            cur.execute("UPDATE dbo.wide SET pad = N'y' WHERE id IN (1001, 4000, 5001, 19000)")
            assert cur.rowcount == 4
        finally:
            mon.close()
        assert len(list(rows)) == 19000
    finally:
        rows.close()
        src.close()


def test_has_unique_key(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.pk_t",
        "DROP TABLE IF EXISTS dbo.no_pk_t",
        "CREATE TABLE dbo.pk_t (id int PRIMARY KEY, region nvarchar(10))",
        "CREATE TABLE dbo.no_pk_t (id int, v int)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        assert src.has_unique_key("pk_t", ["id"]) is True
        assert src.has_unique_key("pk_t", ["id", "region"]) is True  # subset covers
        assert src.has_unique_key("no_pk_t", ["id"]) is False
        assert src.has_unique_key("missing", ["id"]) is None
        assert src.unique_keys("pk_t") == [["id"]]
        assert src.unique_keys("no_pk_t") == []
        assert src.unique_keys("missing") is None
    finally:
        src.close()


def test_unique_keys_lists_each_key_in_its_own_column_order_primary_first(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP VIEW IF EXISTS dbo.uk_v",
        "DROP TABLE IF EXISTS dbo.uk_t",
        "CREATE TABLE dbo.uk_t (number int NOT NULL, region nvarchar(10) NOT NULL, id int NOT NULL, "
        "CONSTRAINT a_first_by_name UNIQUE (region, number), CONSTRAINT z_pk PRIMARY KEY (id))",
        "CREATE VIEW dbo.uk_v AS SELECT id, region FROM dbo.uk_t",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        assert src.unique_keys("uk_t") == [["id"], ["region", "number"]]
        assert src.unique_keys("uk_v") is None
    finally:
        src.close()


def test_has_unique_key_counts_only_usable_key_columns(mssql_config):
    # M-09: an INCLUDE column counted as a key column (false CONFIG_ERROR); a *disabled*
    # unique index still "proved" uniqueness over duplicate rows (silent collapse); and the
    # unquoted OBJECT_ID('schema.table') couldn't find a dotted table name.
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.inc_t",
        "DROP TABLE IF EXISTS dbo.dis_t",
        "DROP TABLE IF EXISTS dbo.[my.t]",
        "CREATE TABLE dbo.inc_t (a int NOT NULL, b int)",
        "CREATE UNIQUE INDEX inc_a ON dbo.inc_t (a) INCLUDE (b)",
        "CREATE TABLE dbo.dis_t (a int NOT NULL, b int)",
        "CREATE UNIQUE INDEX dis_a ON dbo.dis_t (a)",
        "ALTER INDEX dis_a ON dbo.dis_t DISABLE",
        "INSERT INTO dbo.dis_t VALUES (1, 1), (1, 2)",
        "CREATE TABLE dbo.[my.t] (id int NOT NULL PRIMARY KEY)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        assert src.has_unique_key("inc_t", ["a"]) is True
        assert src.has_unique_key("dis_t", ["a"]) is False
        assert src.has_unique_key("my.t", ["id"]) is True
    finally:
        src.close()


def test_extracts_datetimeoffset_and_sql_variant(mssql_config):
    # M-10: both types were mapped by discover but pyodbc can't read them ("ODBC SQL type
    # -155 / -150 is not yet supported"), so every extract of such a table failed.
    from datetime import datetime, timedelta, timezone

    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.odd_t",
        "CREATE TABLE dbo.odd_t (id int NOT NULL PRIMARY KEY, ts datetimeoffset(7), v sql_variant)",
        "INSERT INTO dbo.odd_t VALUES "
        "(1, '2026-01-02 03:04:05.1234567 +05:30', CAST(CAST(42 AS int) AS sql_variant)), "
        "(2, NULL, CAST(N'text' AS sql_variant))",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        schema = src.discover("odd_t")
        rows = sorted((r.data for r in src.extract("odd_t", None)), key=lambda d: d["id"])
    finally:
        src.close()
    assert schema.columns["ts"] == "timestamp(7) with time zone"
    assert schema.columns["v"] == "text"
    assert rows[0]["ts"] == datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert rows[0]["ts"].text == "2026-01-02T03:04:05.1234567+05:30"
    assert rows[0]["v"] == "42"
    assert rows[1]["ts"] is None
    assert rows[1]["v"] == "text"


def test_extracts_rowversion_and_clr_types(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.clr_t",
        "CREATE TABLE dbo.clr_t (id int NOT NULL PRIMARY KEY, rv rowversion, h hierarchyid, g geography, m geometry)",
        "INSERT INTO dbo.clr_t (id, h, g, m) VALUES "
        "(1, '/1/', geography::Point(47.65, -122.35, 4326), geometry::STGeomFromText('LINESTRING (0 0, 1 1)', 0)), "
        "(2, NULL, NULL, NULL)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        schema = src.discover("clr_t")
        rows = sorted((r.data for r in src.extract("clr_t", None)), key=lambda d: d["id"])
    finally:
        src.close()
    assert (schema.columns["rv"], schema.columns["h"], schema.columns["g"]) == (
        "bytea",
        "text",
        "text",
    )
    assert isinstance(rows[0]["rv"], bytes) and len(rows[0]["rv"]) == 8
    assert rows[0]["h"] == "/1/"
    assert rows[0]["g"] == "POINT (-122.35 47.65)"
    assert rows[0]["m"] == "LINESTRING (0 0, 1 1)"
    assert (rows[1]["h"], rows[1]["g"], rows[1]["m"]) == (None, None, None)


@pytest.mark.parametrize(
    "column_type, values, watermark",
    [
        ("datetime", ("'2024-01-02T03:04:05.123'", "'2024-01-03T00:00:00'"), "2024-01-02T03:04:05.123000"),
        ("datetime2(7)", ("'2024-01-02T03:04:05.1234567'", "'2024-01-03T00:00:00'"), "2024-01-02T03:04:05.123456"),
        ("date", ("'2024-01-02'", "'2024-01-03'"), "2024-01-02"),
        (
            "datetimeoffset",
            ("'2024-01-02T03:04:05.123+02:00'", "'2024-01-03T00:00:00+02:00'"),
            "2024-01-02T03:04:05.123000+02:00",
        ),
    ],
)
def test_incremental_watermark_round_trips_for_temporal_cursors(mssql_config, column_type, values, watermark):
    # M-11: the stored watermark (isoformat, 6 fractional digits) was bound back as a string;
    # datetime rejects that ("Conversion failed when converting date and/or time from
    # character string"), so every run after the first failed.
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.wm_t",
        f"CREATE TABLE dbo.wm_t (id int NOT NULL PRIMARY KEY, c {column_type})",
        f"INSERT INTO dbo.wm_t VALUES (1, {values[0]}), (2, {values[1]})",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        state = {"cursor_column": "c", "cursor_value": watermark, "inclusive": True}
        rows = list(src.extract("wm_t", read_of(state)))
    finally:
        src.close()
    assert sorted(r.data["id"] for r in rows) == [1, 2]


def test_incremental_rowversion_watermark_round_trips(mssql_config):
    from ferryman.worker.executor import _serialize_cursor

    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.rv_t",
        "CREATE TABLE dbo.rv_t (id int NOT NULL PRIMARY KEY, name nvarchar(10), rv rowversion)",
        "INSERT INTO dbo.rv_t (id, name) VALUES (1, 'a'), (2, 'b')",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        first = list(src.extract("rv_t", None))
        watermark = _serialize_cursor(max(r.data["rv"] for r in first))
        _mssql_exec(mssql_config, "UPDATE dbo.rv_t SET name = 'a2' WHERE id = 1")
        state = {"cursor_column": "rv", "cursor_value": watermark, "inclusive": False}
        rows = list(src.extract("rv_t", read_of(state)))
    finally:
        src.close()
    assert [(r.data["id"], r.data["name"]) for r in rows] == [(1, "a2")]


def test_list_streams(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.aa",
        "DROP TABLE IF EXISTS dbo.bb",
        "CREATE TABLE dbo.aa (id int)",
        "CREATE TABLE dbo.bb (id int)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        streams = src.list_streams()
    finally:
        src.close()
    assert {"aa", "bb"} <= set(streams)


def _mssql_primary_key(config, stream):
    src = AzureSqlSource()
    src.connect(config)
    try:
        return src.discover(stream).primary_key
    finally:
        src.close()


def test_discover_reports_the_primary_key_in_key_order(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.pk_pairs",
        "CREATE TABLE dbo.pk_pairs (a int NOT NULL, b int NOT NULL, c int, CONSTRAINT pk_pairs_key PRIMARY KEY (b, a))",
    )
    assert _mssql_primary_key(mssql_config, "pk_pairs") == ["b", "a"]


def test_a_table_without_a_primary_key_reports_none_even_with_a_unique_index(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.pk_loose",
        "CREATE TABLE dbo.pk_loose (id int NOT NULL, name nvarchar(20))",
        "CREATE UNIQUE INDEX pk_loose_id ON dbo.pk_loose (id)",
    )
    assert _mssql_primary_key(mssql_config, "pk_loose") == []


def test_a_view_has_no_primary_key(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP VIEW IF EXISTS dbo.pk_view",
        "DROP TABLE IF EXISTS dbo.pk_base",
        "CREATE TABLE dbo.pk_base (id int NOT NULL PRIMARY KEY)",
    )
    _mssql_exec(mssql_config, "CREATE VIEW dbo.pk_view AS SELECT id FROM dbo.pk_base")
    assert _mssql_primary_key(mssql_config, "pk_view") == []


def test_the_namespace_is_the_schema():
    assert AzureSqlSource.namespace_key == "schema"
    assert AzureSqlSource.namespace_label == "Schema"
    assert AzureSqlSource.default_namespace == "dbo"


def test_list_namespaces_returns_user_schemas_and_no_system_ones(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP SCHEMA IF EXISTS ns_sales",
        "CREATE SCHEMA ns_sales",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        namespaces = src.list_namespaces()
    finally:
        src.close()
        _mssql_exec(mssql_config, "DROP SCHEMA IF EXISTS ns_sales")
    assert "dbo" in namespaces and "ns_sales" in namespaces
    assert not {"sys", "INFORMATION_SCHEMA", "guest", "db_owner", "db_datareader"} & set(namespaces)
    assert namespaces == sorted(namespaces)


# Regression: the destination compares SourceSchema type strings against what
# format_type() reports for the existing final table. A non-canonical alias
# (`timestamp` vs `timestamp without time zone`) compares unequal and is not a
# widening in either direction, so reconcile raised PipelineConfigError on every
# run after the table was first created — a terminal CONFIG_ERROR that bricked
# the pipeline. Every mapped type must survive that round trip unchanged.
_MAPPED_TYPES = [
    _sqlserver_to_pg_type(t, ln, p, s)
    for t, ln, p, s in [
        ("int", None, None, None),
        ("bigint", None, None, None),
        ("smallint", None, None, None),
        ("tinyint", None, None, None),
        ("bit", None, None, None),
        ("decimal", None, 10, 2),
        ("money", None, None, None),
        ("float", None, None, None),
        ("real", None, None, None),
        ("nvarchar", 50, None, None),
        ("nvarchar", -1, None, None),
        ("char", 10, None, None),
        ("date", None, None, None),
        ("datetime", None, None, None),
        ("datetime2", None, None, None),
        ("smalldatetime", None, None, None),
        ("datetimeoffset", None, None, None),
        ("time", None, None, None),
        ("uniqueidentifier", None, None, None),
        ("varbinary", -1, None, None),
    ]
]


@pytest.mark.parametrize("pg_type", sorted(set(_MAPPED_TYPES)))
def test_mapped_types_round_trip_through_postgres(pg_config, pg_type):
    import psycopg2

    conn = psycopg2.connect(**pg_config)
    try:
        with conn.cursor() as cur:
            cur.execute(f"CREATE TABLE roundtrip_check (c {pg_type})")
            cur.execute(
                "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid "
                "WHERE c.relname = 'roundtrip_check' AND a.attname = 'c'"
            )
            reported = cur.fetchone()[0]
            cur.execute("DROP TABLE roundtrip_check")
        conn.commit()
    finally:
        conn.close()

    assert reported == pg_type, (
        f"source emits {pg_type!r} but Postgres reports {reported!r}; reconcile compares these as strings and will fail"
    )


def test_cancel_interrupts_the_newest_cursor():
    from unittest.mock import MagicMock

    older, newest = MagicMock(), MagicMock()
    src = AzureSqlSource()
    src._conn = MagicMock()
    src._conn.cursor.side_effect = [older, newest]
    src._cursor()
    src._cursor()
    src.cancel()
    newest.cancel.assert_called_once()
    older.cancel.assert_not_called()


def test_cancel_before_any_statement_does_nothing():
    AzureSqlSource().cancel()


def test_cancel_from_another_thread_interrupts_a_running_statement(mssql_config):
    # What the heartbeat thread does to a run past its time limit. pyodbc's Cursor.cancel is
    # SQLCancel, meant to be called from another thread while the statement runs there.
    import threading
    import time

    import pyodbc

    src = AzureSqlSource()
    src.connect(mssql_config)
    errors = []

    def blocked():
        try:
            src._cursor().execute("WAITFOR DELAY '00:00:30'")
        except Exception as exc:
            errors.append(exc)

    try:
        thread = threading.Thread(target=blocked)
        started = time.monotonic()
        thread.start()
        time.sleep(1)
        src.cancel()
        thread.join(15)
        assert len(errors) == 1 and isinstance(errors[0], pyodbc.Error)
        assert time.monotonic() - started < 10
    finally:
        src.close()


def _read_capped(config, page_size, state):
    # Capped runs until one reads to the end, each from where the last stopped, the position
    # round-tripped through the checkpoint as the executor stores it.
    from ferryman.worker.executor import _serialize_cursor

    chunks = []
    for _ in range(20):  # a position that doesn't move would read the same rows forever
        src = AzureSqlSource()
        src.connect({**config, "page_size": page_size})
        try:
            chunks.append([r.data["id"] for r in src.extract("capped", read_of(state))])
            resume = src.resume_position()
        finally:
            src.close()
        if resume is None:
            return chunks
        state = {
            **state,
            "resume": {
                "cursor": _serialize_cursor(resume["cursor"]),
                "key": [_serialize_cursor(v) for v in resume["key"]],
            },
        }
    pytest.fail(f"never reached the end: {chunks[:3]}")


@pytest.mark.parametrize("index", [True, False])
def test_a_capped_read_goes_in_cursor_then_key_order_with_nulls_first(mssql_config, mocker, index):
    pages = mocker.spy(AzureSqlSource, "_has_index_ordered_by")
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.capped",
        "CREATE TABLE dbo.capped (id int NOT NULL PRIMARY KEY, v int)",
        *(["CREATE INDEX ix_v ON dbo.capped (v)"] if index else []),
        "INSERT INTO dbo.capped VALUES (5, 10), (2, 10), (9, 10), (1, 10), (4, 20), (3, NULL), "
        "(7, 30), (8, NULL), (6, 20)",
    )
    state = {"cursor_column": "v", "cursor_value": None, "inclusive": True, "row_limit": 3, "key_columns": ["id"]}
    for page_size in (1, 2, 1000):
        assert _read_capped(mssql_config, page_size, state) == [[3, 8, 1], [2, 5, 9], [4, 6, 7], []]
    assert all(r is index for r in pages.spy_return_list)


def test_a_capped_read_keeps_datetime2_positions_exact(mssql_config):
    # Distinct only in the seventh digit, which pyodbc drops: the position is the exact text.
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.capped",
        "CREATE TABLE dbo.capped (id int NOT NULL PRIMARY KEY, v datetime2(7))",
        "CREATE INDEX ix_v ON dbo.capped (v)",
        *(f"INSERT INTO dbo.capped VALUES ({d}, '2026-01-01T00:00:00.123456{8 - d}')" for d in range(1, 8)),
    )
    state = {"cursor_column": "v", "cursor_value": None, "inclusive": True, "row_limit": 2, "key_columns": ["id"]}
    for page_size in (1, 1000):
        assert _read_capped(mssql_config, page_size, state) == [[7, 6], [5, 4], [3, 2], [1]]


@pytest.mark.parametrize("inclusive, expected", [(True, [[4, 2], [3]]), (False, [[4, 3], []])])
def test_a_capped_read_without_a_position_starts_at_the_watermark(mssql_config, inclusive, expected):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.capped",
        "CREATE TABLE dbo.capped (id int NOT NULL PRIMARY KEY, v int)",
        "INSERT INTO dbo.capped VALUES (1, 10), (2, 20), (3, 30), (4, NULL)",
    )
    state = {"cursor_column": "v", "cursor_value": 20, "inclusive": inclusive, "row_limit": 2, "key_columns": ["id"]}
    assert _read_capped(mssql_config, 1000, state) == expected


# CHANGE_TRACKING (#182) ---------------------------------------------------------------------
# tempdb can't be change-tracked, so these read a database of their own, with change tracking
# and snapshot isolation on.


@pytest.fixture
def ct_config(mssql_config):
    _mssql_exec(mssql_config, "IF DB_ID('dr_ct') IS NULL CREATE DATABASE dr_ct")
    config = {**mssql_config, "database": "dr_ct"}
    _mssql_exec(
        config,
        "IF CHANGE_TRACKING_CURRENT_VERSION() IS NULL "
        "ALTER DATABASE dr_ct SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 2 DAYS, AUTO_CLEANUP = ON)",
        "ALTER DATABASE dr_ct SET ALLOW_SNAPSHOT_ISOLATION ON",
    )
    return config


def _tracked(config, rows="(1, N'a'), (2, N'b'), (3, N'c')"):
    import uuid

    table = f"ct_{uuid.uuid4().hex[:10]}"
    _mssql_exec(
        config,
        f"CREATE TABLE dbo.{table} (id int NOT NULL PRIMARY KEY, name nvarchar(20))",
        f"ALTER TABLE dbo.{table} ENABLE CHANGE_TRACKING",
        f"INSERT INTO dbo.{table} VALUES {rows}",
    )
    return table


def _read_changes(config, table, checkpoint):
    src = AzureSqlSource()
    src.connect(config)
    try:
        records = list(src.extract(table, read_of({"checkpoint": checkpoint})))
        level = (
            src._conn.cursor()
            .execute("SELECT transaction_isolation_level FROM sys.dm_exec_sessions WHERE session_id = @@SPID")
            .fetchone()[0]
        )
        assert level == 2  # READ COMMITTED again, for anything the connection reads next
        return records, src.checkpoint(), src.extracted_full_snapshot()
    finally:
        src.close()


def _changes(records):
    return sorted((r.operation.value, sorted(r.data.items())) for r in records)


def test_change_tracking_reads_every_row_first_then_each_change(ct_config):
    table = _tracked(ct_config)
    records, first, full = _read_changes(ct_config, table, None)
    assert full is True
    assert _changes(records) == [
        ("INSERT", [("id", 1), ("name", "a")]),
        ("INSERT", [("id", 2), ("name", "b")]),
        ("INSERT", [("id", 3), ("name", "c")]),
    ]
    assert isinstance(first["version"], int)

    _mssql_exec(
        ct_config,
        f"INSERT INTO dbo.{table} VALUES (4, N'd')",
        f"UPDATE dbo.{table} SET name = N'bb' WHERE id = 2",
        f"DELETE FROM dbo.{table} WHERE id = 1",
    )
    records, second, full = _read_changes(ct_config, table, first)
    assert full is False
    # A delete has only its key: the row is gone.
    assert _changes(records) == [
        ("DELETE", [("id", 1)]),
        ("INSERT", [("id", 4), ("name", "d")]),
        ("UPDATE", [("id", 2), ("name", "bb")]),
    ]
    assert second["version"] > first["version"]

    records, third, full = _read_changes(ct_config, table, second)
    assert (records, third, full) == ([], second, False)


def test_change_tracking_reads_a_key_change_as_a_delete_and_an_insert(ct_config):
    table = _tracked(ct_config)
    _, checkpoint, _ = _read_changes(ct_config, table, None)
    _mssql_exec(ct_config, f"UPDATE dbo.{table} SET id = 30 WHERE id = 3")
    records, _, _ = _read_changes(ct_config, table, checkpoint)
    assert _changes(records) == [("DELETE", [("id", 3)]), ("INSERT", [("id", 30), ("name", "c")])]


def test_a_key_change_under_part_of_the_primary_key_reads_its_delete_first(ct_config):
    # A pipeline keyed on id, unique within PRIMARY KEY (id, line): changing line is a delete and an
    # insert of id 1 in one version, and the destination keeps a key's last row, so the delete
    # must come first or HARD_DELETE removes the live row.
    import uuid

    table = f"ct_{uuid.uuid4().hex[:10]}"
    _mssql_exec(
        ct_config,
        f"CREATE TABLE dbo.{table} (id int NOT NULL UNIQUE, line int NOT NULL, PRIMARY KEY (line, id))",
        f"ALTER TABLE dbo.{table} ENABLE CHANGE_TRACKING",
        *[f"INSERT INTO dbo.{table} VALUES ({i}, {i})" for i in range(1, 6)],
    )
    _, checkpoint, _ = _read_changes(ct_config, table, None)
    _mssql_exec(ct_config, f"UPDATE dbo.{table} SET line = 100 - line")
    records, _, _ = _read_changes(ct_config, table, checkpoint)
    for i in range(1, 6):
        ops = [r.operation for r in records if r.data["id"] == i]
        assert ops == [Operation.DELETE, Operation.INSERT], (i, ops)


def test_change_tracking_reads_every_row_again_from_a_position_past_the_current_version(ct_config):
    # The database was restored from a backup older than the saved position.
    table = _tracked(ct_config)
    _, checkpoint, _ = _read_changes(ct_config, table, None)
    records, after, full = _read_changes(ct_config, table, {"version": checkpoint["version"] + 1000})
    assert full is True
    assert len(records) == 3
    assert after == checkpoint


def test_change_tracking_reads_every_row_again_once_its_position_is_gone(ct_config, mocker):
    # Turning tracking off and on for the table discards its changes, as the cleanup does past
    # CHANGE_RETENTION: the position is below CHANGE_TRACKING_MIN_VALID_VERSION.
    table = _tracked(ct_config)
    _, checkpoint, _ = _read_changes(ct_config, table, None)
    _mssql_exec(
        ct_config,
        f"UPDATE dbo.{table} SET name = N'lost' WHERE id = 1",
        f"DELETE FROM dbo.{table} WHERE id = 2",
        f"ALTER TABLE dbo.{table} DISABLE CHANGE_TRACKING",
        f"ALTER TABLE dbo.{table} ENABLE CHANGE_TRACKING",
    )
    log = mocker.patch("ferryman.connectors.sources.azure_sql.log")
    records, after, full = _read_changes(ct_config, table, checkpoint)
    assert full is True  # so HARD_DELETE drops id 2, whose delete was lost
    assert _changes(records) == [("INSERT", [("id", 1), ("name", "lost")]), ("INSERT", [("id", 3), ("name", "c")])]
    assert after["version"] > checkpoint["version"]
    assert "no longer holds the changes" in log.warning.call_args.args[0]


def test_a_paused_change_read_holds_no_lock_a_writer_waits_on(ct_config):
    # The read is a snapshot transaction handing rows on as they arrive; paused while the worker
    # writes, it must not hold a lock an application's writes wait on.
    import itertools

    import pyodbc

    table = _tracked(ct_config, "(0, N'seed')")
    _, checkpoint, _ = _read_changes(ct_config, table, None)
    _mssql_exec(
        ct_config,
        f"INSERT INTO dbo.{table} SELECT TOP (20000) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)), N'x' "
        "FROM sys.all_columns a CROSS JOIN sys.all_columns b",
    )
    src = AzureSqlSource()
    src.connect(ct_config)
    rows = src.extract(table, read_of({"checkpoint": checkpoint}))
    try:
        list(itertools.islice(rows, 1000))
        writer = pyodbc.connect(_build_connection_string(ct_config), autocommit=True)
        try:
            cur = writer.cursor()
            cur.execute("SET LOCK_TIMEOUT 2000")
            cur.execute(f"UPDATE dbo.{table} SET name = N'y' WHERE id IN (5, 999, 1001, 19000)")
            assert cur.rowcount == 4
        finally:
            writer.close()
        # Read in the snapshot: the update made during the read comes next time.
        assert len(list(rows)) == 19000
    finally:
        rows.close()
        src.close()


def _fix(config, problems):
    # Each problem's T-SQL, run as it is given.
    _mssql_exec(config, *[p.split(" with: ", 1)[1] for p in problems])


def test_change_tracking_prerequisites_each_give_the_t_sql_that_fixes_them(mssql_config):
    import uuid

    database = f"dr_plain_{uuid.uuid4().hex[:8]}"
    _mssql_exec(mssql_config, f"CREATE DATABASE {database}")
    config = {**mssql_config, "database": database}
    _mssql_exec(config, "CREATE TABLE dbo.orders (id int NOT NULL PRIMARY KEY, sku nvarchar(20))")
    src = AzureSqlSource()
    src.connect(config)
    try:
        problems = src.cdc_prerequisite_problems("orders")
    finally:
        src.close()
    assert problems == [
        f"change tracking is off for database {database}. Turn it on with: ALTER DATABASE [{database}] "
        "SET CHANGE_TRACKING = ON (CHANGE_RETENTION = 7 DAYS, AUTO_CLEANUP = ON)",
        f"snapshot isolation is off for database {database}, and change tracking reads its changes in a "
        f"snapshot transaction. Allow it with: ALTER DATABASE [{database}] SET ALLOW_SNAPSHOT_ISOLATION ON",
        "change tracking is off for table dbo.orders. Turn it on with: ALTER TABLE [dbo].[orders] "
        "ENABLE CHANGE_TRACKING",
    ]
    _fix(config, problems)
    src = AzureSqlSource()
    src.connect(config)
    try:
        assert src.cdc_prerequisite_problems("orders") == []
    finally:
        src.close()


def test_change_tracking_needs_a_table_with_a_primary_key(ct_config):
    _mssql_exec(
        ct_config,
        "DROP VIEW IF EXISTS dbo.ct_view",
        "DROP TABLE IF EXISTS dbo.ct_heap",
        "CREATE TABLE dbo.ct_heap (id int NOT NULL, sku nvarchar(20))",
    )
    _mssql_exec(ct_config, "CREATE VIEW dbo.ct_view AS SELECT id FROM dbo.ct_heap")
    src = AzureSqlSource()
    src.connect(ct_config)
    try:
        assert src.cdc_prerequisite_problems("ct_view") == [
            "dbo.ct_view is a view, and change tracking tracks only tables: read its table"
        ]
        assert src.cdc_prerequisite_problems("ct_heap") == [
            "dbo.ct_heap has no primary key, which change tracking needs. Add one with: "
            "ALTER TABLE [dbo].[ct_heap] ADD CONSTRAINT [PK_ct_heap] PRIMARY KEY (<key columns>)",
            "change tracking is off for table dbo.ct_heap. Turn it on with: ALTER TABLE [dbo].[ct_heap] "
            "ENABLE CHANGE_TRACKING",
        ]
    finally:
        src.close()


def test_change_tracking_needs_the_source_user_to_see_the_changes(ct_config):
    table = _tracked(ct_config)
    _mssql_exec(
        ct_config,
        "IF SUSER_ID('dr_reader') IS NULL CREATE LOGIN dr_reader WITH PASSWORD = 'Reader!Pass123'",
        "IF USER_ID('dr_reader') IS NULL CREATE USER dr_reader FOR LOGIN dr_reader",
        f"GRANT SELECT ON dbo.{table} TO dr_reader",
    )
    reader = {**ct_config, "user": "dr_reader", "password": "Reader!Pass123"}
    src = AzureSqlSource()
    src.connect(reader)
    try:
        problems = src.cdc_prerequisite_problems(table)
        assert problems == [
            f"the source user dr_reader can't read the changes to dbo.{table}. Allow it with: "
            f"GRANT VIEW CHANGE TRACKING ON [dbo].[{table}] TO [dr_reader]"
        ]
        _fix(ct_config, problems)
        assert src.cdc_prerequisite_problems(table) == []
        records, checkpoint, _ = _read_changes(reader, table, None)
        assert len(records) == 3
        _mssql_exec(ct_config, f"DELETE FROM dbo.{table} WHERE id = 2")
        records, _, _ = _read_changes(reader, table, checkpoint)
        assert _changes(records) == [("DELETE", [("id", 2)])]
    finally:
        src.close()


# #192: SQL Server change tracking through the worker into Postgres, deletes marked.
def test_change_tracking_soft_deletes_through_a_run(ct_config, pg_config, session, tenant):
    import uuid

    import psycopg2

    from ferryman.connectors.destinations.postgres import PostgresDestination
    from ferryman.connectors.registry import ConnectorRegistry
    from ferryman.db.models.connection import Connection
    from ferryman.db.models.pipeline import Pipeline
    from ferryman.enums import DeleteStrategy, PipelineStatus, RunStatus, ScheduleType, WriteMode
    from ferryman.worker.executor import RunExecutor

    table = _tracked(ct_config)
    sc = Connection(
        is_source=True, id=uuid.uuid4(), tenant_id=tenant.id, name="src", connector="azuresql", config=ct_config
    )
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="dst",
        connector="postgres",
        config={**pg_config, "schema": "public"},
    )
    session.add_all([sc, dc])
    session.flush()
    pipeline = Pipeline(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="ct-soft",
        source_config_id=sc.id,
        destination_config_id=dc.id,
        stream=table,
        read_strategy=ReadStrategy.CHANGE_TRACKING,
        primary_key_columns=["id"],
        write_mode=WriteMode.MERGE,
        delete_strategy=DeleteStrategy.SOFT_DELETE,
        schedule_type=ScheduleType.MANUAL,
        status=PipelineStatus.ACTIVE,
    )
    session.add(pipeline)
    session.flush()
    registry = ConnectorRegistry()
    registry.register_source(AzureSqlSource)
    registry.register_destination(PostgresDestination)
    executor = RunExecutor(session=session, registry=registry, worker_id="w0", batch_size=100)

    def _run():
        run = claimed_run(session, pipeline)
        executor.execute(run.id)
        session.refresh(run)
        assert run.status == RunStatus.SUCCEEDED, run.error_message
        return run

    def _dst_rows():
        conn = psycopg2.connect(**pg_config)
        with conn.cursor() as cur:
            cur.execute(f'SELECT id, name, _deleted_at IS NOT NULL FROM public."{table}" ORDER BY id')
            rows = cur.fetchall()
        conn.close()
        return rows

    first = _run()
    assert _dst_rows() == [(1, "a", False), (2, "b", False), (3, "c", False)]
    assert isinstance(first.checkpoint_data["version"], int)

    _mssql_exec(
        ct_config,
        f"DELETE FROM dbo.{table} WHERE id = 1",
        f"UPDATE dbo.{table} SET name = N'bb' WHERE id = 2",
    )
    second = _run()
    assert _dst_rows() == [(1, "a", True), (2, "bb", False), (3, "c", False)]
    assert second.records_deleted == 1
    assert second.checkpoint_data["version"] > first.checkpoint_data["version"]

    _mssql_exec(ct_config, f"INSERT INTO dbo.{table} VALUES (1, N'a2')")
    _run()
    assert _dst_rows() == [(1, "a2", False), (2, "bb", False), (3, "c", False)]


def test_a_page_that_makes_no_progress_names_the_key_columns_never_a_row_s_values():
    # #337: the message quoted the last row's key, and a failed run's message goes out in alerts.
    class _SamePage:
        description = [("id",), ("email",), ("id",), ("email",)]

        def execute(self, *args):
            pass

        def fetchall(self):
            return [(7, "ann@example.com", 7, "ann@example.com")]

        def close(self):
            pass

    src = AzureSqlSource()
    src._cursor = _SamePage
    src._page_size = 1
    order = [("id", "int", None), ("email", "nvarchar", None)]

    with pytest.raises(RuntimeError) as failed:
        list(src._extract_pages("people", "dbo", "people", order, None, lambda last: (None, [])))

    assert str(failed.value) == "paging dbo.people made no progress past the last row's id, email"


def _copied_read(config, table, copied, state):
    # The records of a read, the statements it ran on the table, and its checkpoint.
    statements = []
    src = AzureSqlSource()
    src.connect({**config, "page_size": 2})
    cursor = src._cursor

    def recording():
        cur = cursor()

        class _Recording:
            def execute(self, statement, *params):
                statements.append(statement)
                return cur.execute(statement, *params)

            def __getattr__(self, name):
                return getattr(cur, name)

        return _Recording()

    src._cursor = recording
    src.copied_columns = copied
    try:
        records = list(src.extract(table, read_of(state)))
        return records, [s for s in statements if f"[{table}]" in s and "sys." not in s], src.checkpoint()
    finally:
        src.close()


@pytest.mark.parametrize(
    "state",
    [
        None,
        {"cursor_column": "v", "cursor_value": 0, "inclusive": True},
        {"cursor_column": "v", "cursor_value": None, "inclusive": True, "row_limit": 2, "key_columns": ["id"]},
    ],
)
def test_a_read_selects_only_the_columns_the_pipeline_copies(mssql_config, state):
    # #263: copied_columns was never read here, so a wide column the pipeline leaves out still
    # crossed the wire on every read, for the executor to drop.
    import uuid

    table = f"wide_{uuid.uuid4().hex[:10]}"
    _mssql_exec(
        mssql_config,
        f"CREATE TABLE dbo.{table} (id int NOT NULL PRIMARY KEY, v int, name nvarchar(20), "
        f"blob nvarchar(max), place geography)",
        f"INSERT INTO dbo.{table} (id, v, name, blob) VALUES (1, 10, N'a', N'x'), (2, 20, N'b', N'y'), (3, 30, N'c', N'z')",
    )

    records, statements, _ = _copied_read(mssql_config, table, ["id", "v", "name"], state)

    assert [sorted(r.data) for r in records] == [["id", "name", "v"]] * (2 if state and "row_limit" in state else 3)
    assert statements and not any("blob" in s or "place" in s for s in statements), statements
    # Every column, as before, for a pipeline that names none.
    records, statements, _ = _copied_read(mssql_config, table, None, state)
    assert sorted(records[0].data) == ["blob", "id", "name", "place", "v"]


def test_change_tracking_selects_the_copied_columns_and_the_table_s_key(ct_config):
    # #263, for the snapshot and the changes query. The table's key stays whether or not the
    # pipeline copies all of it: the join and a delete need it.
    import uuid

    table = f"ct_{uuid.uuid4().hex[:10]}"
    _mssql_exec(
        ct_config,
        f"CREATE TABLE dbo.{table} (id int NOT NULL UNIQUE, line int NOT NULL, name nvarchar(20), "
        f"blob nvarchar(max), PRIMARY KEY (line, id))",
        f"ALTER TABLE dbo.{table} ENABLE CHANGE_TRACKING",
        f"INSERT INTO dbo.{table} VALUES (1, 1, N'a', N'x'), (2, 2, N'b', N'y')",
    )

    records, statements, checkpoint = _copied_read(ct_config, table, ["id", "name"], {"checkpoint": None})
    assert [sorted(r.data) for r in records] == [["id", "name"]] * 2
    assert not any("blob" in s for s in statements), statements

    _mssql_exec(
        ct_config,
        f"UPDATE dbo.{table} SET name = N'aa' WHERE id = 1",
        f"DELETE FROM dbo.{table} WHERE id = 2",
    )
    records, statements, _ = _copied_read(ct_config, table, ["id", "name"], {"checkpoint": checkpoint})
    assert _changes(records) == [
        ("DELETE", [("id", 2), ("line", 2)]),
        ("UPDATE", [("id", 1), ("line", 1), ("name", "aa")]),
    ]
    assert any("CHANGETABLE" in s for s in statements) and not any("blob" in s for s in statements), statements


def test_seven_fractional_digits_are_read_whole(mssql_config):
    # pyodbc cuts datetime2, datetimeoffset and time to microseconds; the read keeps all seven
    # (#264), in a full read, a watermark read, a capped read and a change-tracking read alike.
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.exact",
        "CREATE TABLE dbo.exact (id int PRIMARY KEY, at datetime2(7), seen datetimeoffset(7), "
        "clock time(7), coarse datetime2(3))",
        "INSERT INTO dbo.exact VALUES (1, '2024-01-02 03:04:05.1234567', '2024-01-02 03:04:05.1234567 +01:00', "
        "'03:04:05.1234567', '2024-01-02 03:04:05.123'), (2, NULL, NULL, NULL, NULL)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        assert src.discover("exact").columns["at"] == "timestamp(7) without time zone"
        reads = {
            "full": list(src.extract("exact", None)),
            "watermark": list(
                src.extract(
                    "exact", read_of({"cursor_column": "at", "cursor_value": "2024-01-01T00:00:00", "inclusive": True})
                )
            ),
            "capped": list(
                src.extract(
                    "exact",
                    read_of({"cursor_column": "at", "cursor_value": None, "row_limit": 10, "key_columns": ["id"]}),
                )
            ),
        }
    finally:
        src.close()
    for how, rows in reads.items():
        row = next(r.data for r in rows if r.data["id"] == 1)
        assert row["at"].text == "2024-01-02T03:04:05.1234567", how
        assert row["at"] == datetime(2024, 1, 2, 3, 4, 5, 123456), how
        assert row["seen"].text == "2024-01-02T03:04:05.1234567+01:00", how
        assert row["clock"].text == "03:04:05.1234567", how
        # Three digits are read as pyodbc reads them.
        assert row["coarse"] == datetime(2024, 1, 2, 3, 4, 5, 123000) and not hasattr(row["coarse"], "text"), how
    nulls = next(r.data for r in reads["full"] if r.data["id"] == 2)
    assert nulls["at"] is None and nulls["seen"] is None and nulls["clock"] is None


def test_a_change_tracking_read_keeps_seven_digits_in_a_change_and_a_deleted_key(ct_config):
    import uuid

    table = f"ct_{uuid.uuid4().hex[:10]}"
    _mssql_exec(
        ct_config,
        f"CREATE TABLE dbo.{table} (at datetime2(7) NOT NULL PRIMARY KEY, name nvarchar(20))",
        f"ALTER TABLE dbo.{table} ENABLE CHANGE_TRACKING",
        f"INSERT INTO dbo.{table} VALUES ('2024-01-02 03:04:05.1234567', N'a'), ('2024-01-02 03:04:05.1234568', N'b')",
    )
    first, version, _ = _read_changes(ct_config, table, None)
    assert sorted(r.data["at"].text for r in first) == ["2024-01-02T03:04:05.1234567", "2024-01-02T03:04:05.1234568"]
    _mssql_exec(
        ct_config,
        f"UPDATE dbo.{table} SET name = N'aa' WHERE at = '2024-01-02 03:04:05.1234567'",
        f"DELETE FROM dbo.{table} WHERE at = '2024-01-02 03:04:05.1234568'",
    )
    changes, _, full = _read_changes(ct_config, table, version)
    assert full is False
    assert sorted((r.operation.value, r.data["at"].text) for r in changes) == [
        ("DELETE", "2024-01-02T03:04:05.1234568"),
        ("UPDATE", "2024-01-02T03:04:05.1234567"),
    ]


def test_exact_text_cuts_to_fewer_digits_and_never_rounds():
    value = _exact_value("2024-01-02 03:04:05.9999995 +01:00")
    assert exact_text(value, 3) == "2024-01-02T03:04:05.999+01:00"
    assert exact_text(value, 0) == "2024-01-02T03:04:05+01:00"
    assert exact_text(datetime(2024, 1, 2, 3, 4, 5, 999999), 3) == "2024-01-02T03:04:05.999"
    assert exact_text(datetime(2024, 1, 2, 3, 4, 5), 3) == "2024-01-02T03:04:05"


# A watermark or capped position the column can't take (#442) -----------------------------------


def _unique_table(prefix):
    import uuid

    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def test_a_watermark_is_checked_against_the_columns_declared_type(mssql_config):
    # Against bare decimal, decimal(18,0), a decimal(38,2) watermark past 10^18 doesn't fit, and a
    # healthy pipeline stopped as a configuration error.
    table = _unique_table("w")
    _mssql_exec(
        mssql_config,
        f"CREATE TABLE dbo.{table} (id int NOT NULL PRIMARY KEY, amount decimal(38,2))",
        f"INSERT INTO dbo.{table} VALUES (1, 1000000000000000000.25), (2, 2000000000000000000.50)",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        state = {"cursor_column": "amount", "cursor_value": "1000000000000000000.25", "inclusive": True}
        assert sorted(r.data["id"] for r in src.extract(table, read_of(state))) == [1, 2]
    finally:
        src.close()


@pytest.mark.parametrize("key_type", ["datetime", "datetime2(3)", "int"])
def test_a_capped_runs_position_its_key_column_cant_take_names_no_value(mssql_config, key_type):
    # The key column's type changed since the capped run stopped: its position is the user's to
    # fix, and SQL Server's error, or Python's, quotes the stored value, a row's.
    import traceback

    from ferryman.errors import PipelineConfigError

    table = _unique_table("p")
    _mssql_exec(mssql_config, f"CREATE TABLE dbo.{table} (id {key_type} NOT NULL PRIMARY KEY, seq int)")
    value = "-".join(["SECRET", "4713"])
    state = {
        "cursor_column": "seq",
        "cursor_value": 1,
        "inclusive": True,
        "row_limit": 10,
        "key_columns": ["id"],
        "resume": {"cursor": 1, "key": [value]},
    }
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        with pytest.raises(PipelineConfigError, match="Where the last capped run stopped") as failed:
            list(src.extract(table, read_of(state)))
    finally:
        src.close()
    assert value not in "".join(traceback.format_exception(failed.value))


def test_a_schema_named_like_a_role_is_offered_and_a_roles_own_is_not(mssql_config):
    _mssql_exec(mssql_config, "IF SCHEMA_ID('db_sales') IS NULL EXEC('CREATE SCHEMA db_sales')")
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        namespaces = src.list_namespaces()
    finally:
        src.close()
    assert {"dbo", "db_sales"} <= set(namespaces)
    assert not {"db_owner", "db_datareader", "sys", "guest", "INFORMATION_SCHEMA"} & set(namespaces)


def test_a_hidden_column_is_read_with_its_values(mssql_config):
    _mssql_exec(
        mssql_config,
        "IF OBJECT_ID('dbo.temporal') IS NOT NULL ALTER TABLE dbo.temporal SET (SYSTEM_VERSIONING = OFF)",
        "DROP TABLE IF EXISTS dbo.temporal",
        "DROP TABLE IF EXISTS dbo.temporal_history",
        "CREATE TABLE dbo.temporal (id int NOT NULL PRIMARY KEY, "
        "since datetime2 GENERATED ALWAYS AS ROW START HIDDEN NOT NULL, "
        "until datetime2 GENERATED ALWAYS AS ROW END HIDDEN NOT NULL, "
        "PERIOD FOR SYSTEM_TIME (since, until)) "
        "WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.temporal_history))",
        "INSERT INTO dbo.temporal (id) VALUES (1), (2)",
    )
    for page_size in (1, 1000):
        rows = _extract_paged(mssql_config, "temporal", page_size)
        assert [set(r) for r in rows] == [{"id", "since", "until"}] * 2
        assert all(r["since"] is not None and r["until"] is not None for r in rows)


def test_a_graph_table_is_read_without_its_internal_columns(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.likes",
        "DROP TABLE IF EXISTS dbo.person",
        "CREATE TABLE dbo.person (id int NOT NULL PRIMARY KEY) AS NODE",
        "CREATE TABLE dbo.likes (weight int) AS EDGE",
        "INSERT INTO dbo.person (id) VALUES (1), (2)",
        "INSERT INTO dbo.likes ($from_id, $to_id, weight) SELECT a.$node_id, b.$node_id, 5 "
        "FROM dbo.person a JOIN dbo.person b ON a.id = 1 AND b.id = 2",
    )
    src = AzureSqlSource()
    src.connect(mssql_config)
    try:
        for stream, count, prefixes in (
            ("person", 2, ["$node_id_", "id"]),
            ("likes", 1, ["$edge_id_", "$from_id_", "$to_id_", "weight"]),
        ):
            columns = list(src.discover(stream).columns)
            assert all(c.startswith(p) for c, p in zip(columns, prefixes, strict=True)), columns
            rows = [r.data for r in src.extract(stream, read_of(None))]
            assert len(rows) == count
            assert all(set(r) == set(columns) and None not in r.values() for r in rows)
    finally:
        src.close()
