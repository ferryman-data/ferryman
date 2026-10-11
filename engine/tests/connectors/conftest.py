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
    from pathlib import Path

    try:
        import docker
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers/docker not installed")

    tag = "dataroute-pg-wal2json:16"
    dockerfile_dir = Path(__file__).resolve().parents[1] / "wal2json"
    try:
        # Build a wal2json-capable Postgres image (no stock image ships the plugin).
        # Docker layer-caches it, so this is a one-time cost.
        docker.from_env().images.build(path=str(dockerfile_dir), tag=tag, rm=True)
        container = PostgresContainer(tag).with_command(
            "postgres -c wal_level=logical -c max_wal_senders=10 -c max_replication_slots=10"
        )
        container.start()
    except Exception as exc:
        pytest.skip(f"CDC wal2json container unavailable (is Docker running?): {exc}")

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


_MSSQL_PASSWORD = "DataRoute!Pass123"


@pytest.fixture(scope="session")
def _mssql_container():
    # Integration tests for the Azure SQL source run against a real SQL Server container
    # (T-SQL/wire-compatible with Azure SQL). They skip unless pyodbc + its ODBC driver
    # AND Docker are available — that heavy setup lives in the worker image / CI, not on
    # every dev machine.
    try:
        import pyodbc
    except Exception as exc:  # ImportError or missing native libodbc
        pytest.skip(f"pyodbc / ODBC driver unavailable: {exc}")
    # The tests mix autocommit helper connections with the source's own (autocommit off).
    # Through the ODBC pool a helper could get a connection still in implicit-transaction
    # mode, leave its DDL uncommitted, and block any other session touching the table.
    pyodbc.pooling = False
    try:
        from testcontainers.mssql import SqlServerContainer
    except ImportError:
        pytest.skip("testcontainers mssql module not installed")
    try:
        container = SqlServerContainer(
            "mcr.microsoft.com/mssql/server:2022-latest", password=_MSSQL_PASSWORD
        )
        container.start()
    except Exception as exc:
        pytest.skip(f"SQL Server container unavailable (is Docker running?): {exc}")
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def mssql_config(_mssql_container):
    c = _mssql_container
    return {
        "server": c.get_container_host_ip(),
        "port": int(c.get_exposed_port(1433)),
        "database": "tempdb",
        "user": "sa",
        "password": _MSSQL_PASSWORD,
        "encrypt": "no",
        "trust_server_certificate": "yes",
    }
