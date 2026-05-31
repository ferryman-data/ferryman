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


def _container_config(container) -> dict:
    return {
        "host": container.get_container_host_ip(),
        "port": int(container.get_exposed_port(5432)),
        "dbname": container.dbname,
        "user": container.username,
        "password": container.password,
    }


def _reset_database(config, drop_slots=False) -> None:
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        if drop_slots:
            cur.execute(
                "SELECT slot_name FROM pg_replication_slots WHERE slot_name LIKE 'dr_slot_%'"
            )
            for (slot,) in cur.fetchall():
                cur.execute("SELECT pg_drop_replication_slot(%s)", (slot,))
        cur.execute(
            "SELECT nspname FROM pg_namespace "
            "WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema'"
        )
        for (schema,) in cur.fetchall():
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        cur.execute("CREATE SCHEMA public")
    conn.close()


@pytest.fixture
def pg_config(_pg_container):
    config = _container_config(_pg_container)
    _reset_database(config)
    return config


@pytest.fixture(scope="session")
def _cdc_container():
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers not installed")

    try:
        container = PostgresContainer("postgres:16-alpine").with_command(
            "postgres -c wal_level=logical -c max_wal_senders=10 -c max_replication_slots=10"
        )
        container.start()
    except Exception as exc:
        pytest.skip(f"CDC Postgres container unavailable (is Docker running?): {exc}")

    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def cdc_pg_config(_cdc_container):
    config = _container_config(_cdc_container)
    # Replication slots persist server-side; drop leftovers or they leak across tests.
    _reset_database(config, drop_slots=True)
    return config
