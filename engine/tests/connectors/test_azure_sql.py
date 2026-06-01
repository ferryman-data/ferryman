import pytest

from dataroute.connectors.sources.azure_sql import (
    AzureSqlSource,
    _build_connection_string,
    _build_extract_query,
    _sqlserver_to_pg_type,
)
from dataroute.enums import ReadStrategy


def test_registered_name():
    assert AzureSqlSource.name == "azuresql"


def test_supported_strategies():
    assert AzureSqlSource.supported_strategies == [
        ReadStrategy.FULL_LOAD,
        ReadStrategy.INCREMENTAL,
    ]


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
        ("datetime", None, None, None, "timestamp"),
        ("datetime2", None, None, None, "timestamp"),
        ("smalldatetime", None, None, None, "timestamp"),
        ("datetimeoffset", None, None, None, "timestamp with time zone"),
        ("time", None, None, None, "time"),
        ("uniqueidentifier", None, None, None, "uuid"),
        ("varbinary", -1, None, None, "bytea"),
        ("binary", 16, None, None, "bytea"),
        ("image", None, None, None, "bytea"),
        ("xml", None, None, None, "text"),
        ("geography", None, None, None, "text"),  # unknown -> text
    ],
)
def test_type_mapping(data_type, length, precision, scale, expected):
    assert _sqlserver_to_pg_type(data_type, length, precision, scale) == expected


def test_type_mapping_is_case_insensitive():
    assert _sqlserver_to_pg_type("INT", None, 10, 0) == "integer"
    assert _sqlserver_to_pg_type("NVarChar", 20, None, None) == "character varying(20)"


def test_decimal_without_precision_falls_back_to_bare_numeric():
    assert _sqlserver_to_pg_type("decimal", None, None, None) == "numeric"


def test_connection_string_explicit():
    cs = _build_connection_string(
        {
            "server": "h.database.windows.net",
            "port": 1433,
            "database": "db",
            "user": "u",
            "password": "p",
            "encrypt": "yes",
            "trust_server_certificate": "no",
            "odbc_driver": "ODBC Driver 18 for SQL Server",
        }
    )
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in cs
    assert "SERVER=h.database.windows.net,1433" in cs
    assert "DATABASE=db" in cs
    assert "UID=u" in cs
    assert "PWD=p" in cs
    assert "Encrypt=yes" in cs
    assert "TrustServerCertificate=no" in cs


def test_connection_string_defaults():
    cs = _build_connection_string({"server": "h", "database": "db", "user": "u", "password": "p"})
    assert "SERVER=h,1433" in cs  # default port
    assert "Encrypt=yes" in cs  # Azure requires encryption
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in cs  # default driver


def test_extract_query_full_load():
    assert _build_extract_query("dbo", "users", None, False) == "SELECT * FROM [dbo].[users]"


def test_extract_query_incremental_inclusive():
    assert (
        _build_extract_query("dbo", "events", "updated_at", True)
        == "SELECT * FROM [dbo].[events] WHERE [updated_at] >= ?"
    )


def test_extract_query_incremental_exclusive():
    assert (
        _build_extract_query("dbo", "events", "updated_at", False)
        == "SELECT * FROM [dbo].[events] WHERE [updated_at] > ?"
    )


def test_extract_query_escapes_bracket_in_identifier():
    assert _build_extract_query("dbo", "we]ird", None, False) == "SELECT * FROM [dbo].[we]]ird]"


# --- Integration tests: real SQL Server container. Skip without pyodbc + Docker.
# Not run in the macOS dev env (no ODBC driver); verified in the worker image / CI.


def _mssql_exec(config, *statements):
    import pyodbc

    from dataroute.connectors.sources.azure_sql import _build_connection_string

    conn = pyodbc.connect(_build_connection_string(config), autocommit=True)
    cur = conn.cursor()
    for stmt in statements:
        cur.execute(stmt)
    cur.close()
    conn.close()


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
        schema = src.discover("dbo.things")
    finally:
        src.close()
    assert schema.columns == {
        "id": "integer",
        "name": "character varying(50)",
        "active": "boolean",
        "price": "numeric(10,2)",
        "created": "timestamp",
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
        rows = list(src.extract("dbo.users", None))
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
        inclusive = list(src.extract(
            "dbo.events", {"cursor_column": "v", "cursor_value": 20, "inclusive": True}
        ))
        exclusive = list(src.extract(
            "dbo.events", {"cursor_column": "v", "cursor_value": 20, "inclusive": False}
        ))
    finally:
        src.close()
    assert sorted(r.data["v"] for r in inclusive) == [20, 30]
    assert sorted(r.data["v"] for r in exclusive) == [30]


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
        assert src.has_unique_key("dbo.pk_t", ["id"]) is True
        assert src.has_unique_key("dbo.pk_t", ["id", "region"]) is True  # subset covers
        assert src.has_unique_key("dbo.no_pk_t", ["id"]) is False
        assert src.has_unique_key("dbo.missing", ["id"]) is None
    finally:
        src.close()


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
