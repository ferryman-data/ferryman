import pytest

from dataroute.connectors.sources.azure_sql import (
    AzureSqlSource,
    _build_connection_string,
    _build_extract_query,
    _cursor_param,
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
    assert "SERVER={h.database.windows.net,1433}" in cs
    assert "DATABASE={db}" in cs
    assert "UID={u}" in cs
    assert "PWD={p}" in cs
    assert "Encrypt=yes" in cs
    assert "TrustServerCertificate=no" in cs


@pytest.mark.parametrize("driver", ["/tmp/evil.so", "FreeTDS", "ODBC Driver 18 for SQL Server;X=1"])
def test_connection_string_refuses_a_driver_outside_the_allow_list(driver):
    # M-03: unixODBC treats DRIVER={/path} as a shared library and loads it, inside the
    # API process for /test, /streams and /schema.
    from dataroute.errors import PipelineConfigError

    with pytest.raises(PipelineConfigError, match="odbc_driver"):
        _build_connection_string(
            {"server": "h", "database": "db", "user": "u", "password": "p", "odbc_driver": driver}
        )


@pytest.mark.parametrize("key", ["encrypt", "trust_server_certificate"])
@pytest.mark.parametrize("value", ["yes;Driver={/tmp/evil.so}", "no;Encrypt=no", "maybe", "", None, True])
def test_connection_string_refuses_tls_flags_outside_yes_no(key, value):
    # Like odbc_driver, these are interpolated unquoted and /test connects stored configs
    # without re-validating them: a value could carry keywords that switch TLS off or
    # override DRIVER.
    from dataroute.errors import PipelineConfigError

    with pytest.raises(PipelineConfigError, match=key):
        _build_connection_string(
            {"server": "h", "database": "db", "user": "u", "password": "p", key: value}
        )


def test_config_schema_restricts_odbc_driver():
    from dataroute.connectors.validation import validate_connector_config
    from dataroute.errors import PipelineConfigError

    config = {"server": "h", "database": "db", "user": "u", "odbc_driver": "/tmp/evil.so"}
    with pytest.raises(PipelineConfigError):
        validate_connector_config(AzureSqlSource(), config)
    validate_connector_config(AzureSqlSource(), {**config, "odbc_driver": "ODBC Driver 17 for SQL Server"})


def _keywords(cs: str) -> list[tuple[str, str]]:
    # ODBC connection-string tokenizer: a {braced} value may hold ';' and '=', with '}}'
    # standing for a literal '}'.
    out, i = [], 0
    while i < len(cs):
        key, _, rest = cs[i:].partition("=")
        i += len(key) + 1
        if cs[i:i + 1] == "{":
            j, value = i + 1, ""
            while True:
                if cs[j] == "}" and cs[j + 1:j + 2] == "}":
                    value, j = value + "}", j + 2
                elif cs[j] == "}":
                    break
                else:
                    value, j = value + cs[j], j + 1
            i = j + 2
        else:
            value = cs[i:].split(";", 1)[0]
            i += len(value) + 1
        out.append((key, value))
    return out


@pytest.mark.parametrize("password", [
    "Data;Route!Pass123",
    "p;TrustServerCertificate=yes;Encrypt=no",
    "has}brace{and=equals",
])
def test_connection_string_values_cannot_inject_keywords(password):
    # M-04: an unbraced PWD=p;TrustServerCertificate=yes turned the password's tail into
    # connection keywords (and any ';' broke the login).
    cs = _build_connection_string(
        {"server": "h", "database": "d;b", "user": "u=x", "password": password}
    )
    pairs = _keywords(cs)
    assert dict(pairs)["PWD"] == password
    assert dict(pairs)["DATABASE"] == "d;b"
    assert dict(pairs)["UID"] == "u=x"
    assert [k for k, _ in pairs].count("TrustServerCertificate") == 1
    assert dict(pairs)["TrustServerCertificate"] == "no"


def test_connection_string_defaults():
    cs = _build_connection_string({"server": "h", "database": "db", "user": "u", "password": "p"})
    assert "SERVER={h,1433}" in cs  # default port
    assert "Encrypt=yes" in cs  # Azure requires encryption
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in cs  # default driver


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
    q = _build_extract_query(
        "dbo", "t", "v", True, columns=[("id", "int"), ("v", "sql_variant"), ("x]y", "int")]
    )
    assert q == (
        "SELECT [id], CAST([v] AS nvarchar(4000)) AS [v], [x]]y] FROM [dbo].[t] "
        "WHERE ([v] >= ? OR [v] IS NULL)"
    )


def test_extract_query_reads_clr_types_as_their_string_form():
    # L-14: pyodbc returns hierarchyid/geography/geometry as raw bytes, which were stored
    # as '\x..' text (hierarchyid /1/ became \x58).
    q = _build_extract_query(
        "dbo", "t", None, False,
        columns=[("id", "int"), ("h", "hierarchyid"), ("g", "geography"), ("m", "geometry")],
    )
    assert q == (
        "SELECT [id], [h].ToString() AS [h], [g].ToString() AS [g], [m].ToString() AS [m] "
        "FROM [dbo].[t]"
    )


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
        schema = src.discover("things")
    finally:
        src.close()
    assert schema.columns == {
        "id": "integer",
        "name": "character varying(50)",
        "active": "boolean",
        "price": "numeric(10,2)",
        "created": "timestamp without time zone",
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
        inclusive = list(src.extract(
            "events", {"cursor_column": "v", "cursor_value": 20, "inclusive": True}
        ))
        exclusive = list(src.extract(
            "events", {"cursor_column": "v", "cursor_value": 20, "inclusive": False}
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
        assert src.has_unique_key("pk_t", ["id"]) is True
        assert src.has_unique_key("pk_t", ["id", "region"]) is True  # subset covers
        assert src.has_unique_key("no_pk_t", ["id"]) is False
        assert src.has_unique_key("missing", ["id"]) is None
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
    assert schema.columns["ts"] == "timestamp with time zone"
    assert schema.columns["v"] == "text"
    assert rows[0]["ts"] == datetime(
        2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone(timedelta(hours=5, minutes=30))
    )
    assert rows[0]["v"] == "42"
    assert rows[1]["ts"] is None
    assert rows[1]["v"] == "text"


def test_extracts_rowversion_and_clr_types(mssql_config):
    _mssql_exec(
        mssql_config,
        "DROP TABLE IF EXISTS dbo.clr_t",
        "CREATE TABLE dbo.clr_t (id int NOT NULL PRIMARY KEY, rv rowversion, "
        "h hierarchyid, g geography, m geometry)",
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
        "bytea", "text", "text",
    )
    assert isinstance(rows[0]["rv"], bytes) and len(rows[0]["rv"]) == 8
    assert rows[0]["h"] == "/1/"
    assert rows[0]["g"] == "POINT (-122.35 47.65)"
    assert rows[0]["m"] == "LINESTRING (0 0, 1 1)"
    assert (rows[1]["h"], rows[1]["g"], rows[1]["m"]) == (None, None, None)


@pytest.mark.parametrize("column_type, values, watermark", [
    ("datetime", ("'2024-01-02T03:04:05.123'", "'2024-01-03T00:00:00'"), "2024-01-02T03:04:05.123000"),
    ("datetime2(7)", ("'2024-01-02T03:04:05.1234567'", "'2024-01-03T00:00:00'"),
     "2024-01-02T03:04:05.123456"),
    ("date", ("'2024-01-02'", "'2024-01-03'"), "2024-01-02"),
    ("datetimeoffset", ("'2024-01-02T03:04:05.123+02:00'", "'2024-01-03T00:00:00+02:00'"),
     "2024-01-02T03:04:05.123000+02:00"),
])
def test_incremental_watermark_round_trips_for_temporal_cursors(
    mssql_config, column_type, values, watermark
):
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
        rows = list(src.extract("wm_t", state))
    finally:
        src.close()
    assert sorted(r.data["id"] for r in rows) == [1, 2]


def test_incremental_rowversion_watermark_round_trips(mssql_config):
    from dataroute.worker.executor import _serialize_cursor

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
        rows = list(src.extract("rv_t", state))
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
        "CREATE TABLE dbo.pk_pairs (a int NOT NULL, b int NOT NULL, c int, "
        "CONSTRAINT pk_pairs_key PRIMARY KEY (b, a))",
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
        ("int", None, None, None), ("bigint", None, None, None),
        ("smallint", None, None, None), ("tinyint", None, None, None),
        ("bit", None, None, None), ("decimal", None, 10, 2),
        ("money", None, None, None), ("float", None, None, None),
        ("real", None, None, None), ("nvarchar", 50, None, None),
        ("nvarchar", -1, None, None), ("char", 10, None, None),
        ("date", None, None, None), ("datetime", None, None, None),
        ("datetime2", None, None, None), ("smalldatetime", None, None, None),
        ("datetimeoffset", None, None, None), ("time", None, None, None),
        ("uniqueidentifier", None, None, None), ("varbinary", -1, None, None),
    ]
]


@pytest.mark.parametrize("pg_type", sorted(set(_MAPPED_TYPES)))
def test_mapped_types_round_trip_through_postgres(pg_config, pg_type):
    import psycopg2

    conn = psycopg2.connect(**pg_config)
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE TABLE roundtrip_check (c {pg_type})')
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
        f"source emits {pg_type!r} but Postgres reports {reported!r}; "
        "reconcile compares these as strings and will fail"
    )
