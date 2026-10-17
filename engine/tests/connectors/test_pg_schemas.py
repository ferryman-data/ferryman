import psycopg2
import pytest

from dataroute.connectors.pg_schemas import create_schema, list_schemas
from dataroute.errors import PipelineConfigError


def _exec(config, *statements):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        for sql in statements:
            cur.execute(sql)
    conn.close()


@pytest.fixture
def conn(pg_config):
    c = psycopg2.connect(**pg_config)
    yield c
    c.close()


def test_lists_user_schemas_and_no_system_ones(pg_config, conn):
    _exec(pg_config, "CREATE SCHEMA sales", "CREATE SCHEMA archive")

    assert list_schemas(conn) == ["archive", "public", "sales"]


def test_leaves_the_connection_usable_after_listing(pg_config, conn):
    list_schemas(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT 1")
        assert cur.fetchone() == (1,)


def test_creates_a_schema_and_is_idempotent(pg_config, conn):
    create_schema(conn, "sales")
    create_schema(conn, "sales")

    assert "sales" in list_schemas(conn)


def test_a_name_with_odd_characters_is_one_identifier_not_sql(pg_config, conn):
    _exec(pg_config, "CREATE TABLE victim (id int)")
    name = 'x"; DROP TABLE victim; --'

    create_schema(conn, name)

    assert name in list_schemas(conn)
    _exec(pg_config, "SELECT * FROM victim")


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "pg_temp_9", "PG_Anything", "information_schema", "a" * 64, "nul\x00byte"],
)
def test_refuses_a_name_postgres_would_reject_or_reserve(conn, bad):
    with pytest.raises(PipelineConfigError):
        create_schema(conn, bad)


def test_a_name_of_exactly_63_bytes_is_fine(conn):
    create_schema(conn, "a" * 63)
    assert "a" * 63 in list_schemas(conn)


def test_a_name_is_limited_in_bytes_not_characters(conn):
    with pytest.raises(PipelineConfigError):
        create_schema(conn, "é" * 40)


def test_a_failed_create_leaves_the_connection_usable(pg_config, conn):
    _exec(pg_config, "CREATE ROLE nocreate LOGIN PASSWORD 'n'")
    _exec(pg_config, f"GRANT CONNECT ON DATABASE {pg_config['dbname']} TO nocreate")
    limited = psycopg2.connect(**{**pg_config, "user": "nocreate", "password": "n"})
    try:
        with pytest.raises(psycopg2.Error):
            create_schema(limited, "denied")
        with limited.cursor() as cur:
            cur.execute("SELECT 1")
            assert cur.fetchone() == (1,)
    finally:
        limited.close()
        _exec(pg_config, "DROP OWNED BY nocreate", "DROP ROLE nocreate")
