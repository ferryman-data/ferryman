import psycopg2
import pytest

from dataroute.connectors.sources.postgres import PostgresSource


def _exec(config, sql):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.close()


def test_source_registered_name():
    assert PostgresSource.name == "postgres"


def test_discover_returns_columns(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text, active boolean)")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        schema = src.discover("users")
    finally:
        src.close()

    assert schema.stream == "users"
    assert set(schema.columns) == {"id", "name", "active"}
    assert schema.columns["id"] == "integer"
    assert schema.columns["active"] == "boolean"


def test_discover_schema_qualified_stream(pg_config):
    _exec(pg_config, "CREATE TABLE public.orders (id int PRIMARY KEY, total numeric)")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        schema = src.discover("public.orders")
    finally:
        src.close()
    assert set(schema.columns) == {"id", "total"}


def test_extract_yields_all_rows(pg_config):
    _exec(pg_config, "CREATE TABLE users (id int PRIMARY KEY, name text)")
    _exec(pg_config, "INSERT INTO users VALUES (1, 'Alice'), (2, 'Bob')")
    src = PostgresSource()
    src.connect(pg_config)
    try:
        rows = list(src.extract("users", None))
    finally:
        src.close()

    assert len(rows) == 2
    by_id = {r.data["id"]: r.data["name"] for r in rows}
    assert by_id == {1: "Alice", 2: "Bob"}
    assert all(r.stream == "users" for r in rows)
    assert all(r.extracted_at is not None for r in rows)
