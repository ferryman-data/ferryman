import psycopg2
import pytest

from dataroute.connectors.sources.postgres import PostgresSource
from dataroute.enums import ReadStrategy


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


def test_source_supports_incremental():
    assert ReadStrategy.INCREMENTAL in PostgresSource.supported_strategies


def _extract_vs(pg_config, state):
    src = PostgresSource()
    src.connect(pg_config)
    try:
        rows = list(src.extract("events", state))
    finally:
        src.close()
    return sorted(r.data["v"] for r in rows)


def test_extract_incremental_inclusive(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30)")
    state = {"cursor_column": "v", "cursor_value": 20, "inclusive": True}
    assert _extract_vs(pg_config, state) == [20, 30]


def test_extract_incremental_exclusive(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30)")
    state = {"cursor_column": "v", "cursor_value": 20, "inclusive": False}
    assert _extract_vs(pg_config, state) == [30]


def test_extract_incremental_no_value_returns_all(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int)")
    _exec(pg_config, "INSERT INTO events VALUES (1, 10), (2, 20), (3, 30)")
    state = {"cursor_column": "v", "cursor_value": None, "inclusive": True}
    assert _extract_vs(pg_config, state) == [10, 20, 30]


def test_extract_incremental_timestamp_cursor(pg_config):
    _exec(pg_config, "CREATE TABLE events (id int PRIMARY KEY, v int, updated_at timestamptz)")
    _exec(pg_config, "INSERT INTO events VALUES "
                     "(1, 10, '2026-01-01T00:00:00+00'), "
                     "(2, 20, '2026-01-02T00:00:00+00'), "
                     "(3, 30, '2026-01-03T00:00:00+00')")
    state = {"cursor_column": "updated_at", "cursor_value": "2026-01-02T00:00:00+00:00", "inclusive": False}
    assert _extract_vs(pg_config, state) == [30]
