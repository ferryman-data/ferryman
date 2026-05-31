import psycopg2
import pytest


@pytest.fixture(scope="session")
def _pg_container():
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers not installed")

    try:
        container = PostgresContainer("postgres:16-alpine")
        container.start()
    except Exception as exc:
        pytest.skip(f"Postgres container unavailable (is Docker running?): {exc}")

    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def pg_config(_pg_container):
    config = {
        "host": _pg_container.get_container_host_ip(),
        "port": int(_pg_container.get_exposed_port(5432)),
        "dbname": _pg_container.dbname,
        "user": _pg_container.username,
        "password": _pg_container.password,
    }
    # Drop every user schema so each test starts with a clean database.
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(
            "SELECT nspname FROM pg_namespace "
            "WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema'"
        )
        for (schema,) in cur.fetchall():
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("CREATE SCHEMA public")
    conn.close()
    return config
