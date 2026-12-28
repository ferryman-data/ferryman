import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg2
import psycopg2.errors
import pytest

from tests.conftest import started, unavailable


@pytest.fixture(scope="session")
def _pg_container():
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")

    try:
        container = PostgresContainer("postgres:16-alpine")
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"Postgres container unavailable (is Docker running?): {exc}", broken=True)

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


def _drop_slots(cur) -> None:
    # A walsender can outlive its client: after a timed-out drain it keeps decoding a large
    # transaction, holding the slot active, and dropping an active slot fails. That failed
    # every later CDC test, depending on timing. End the holder, then drop.
    deadline = time.monotonic() + 30
    while True:
        cur.execute("SELECT slot_name, active_pid FROM pg_replication_slots WHERE slot_name LIKE 'dr_slot_%'")
        slots = cur.fetchall()
        if not slots:
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"replication slots still held: {slots}")
        for slot, pid in slots:
            if pid is not None:
                cur.execute("SELECT pg_terminate_backend(%s)", (pid,))
                continue
            try:
                cur.execute("SELECT pg_drop_replication_slot(%s)", (slot,))
            except psycopg2.errors.ObjectInUse:
                pass
        time.sleep(0.2)


def _reset_database(config, drop_slots=False) -> None:
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        if drop_slots:
            _drop_slots(cur)
        cur.execute(
            "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' AND nspname <> 'information_schema'"
        )
        for (schema,) in cur.fetchall():
            cur.execute(f'DROP SCHEMA IF EXISTS "{schema.replace(chr(34), chr(34) * 2)}" CASCADE')
        cur.execute("CREATE SCHEMA public")
    conn.close()


@pytest.fixture
def pg_config(_pg_container):
    config = _container_config(_pg_container)
    _reset_database(config)
    return config


@pytest.fixture
def pg18_config():
    # What only PostgreSQL 18 has (a virtual generated column).
    try:
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")

    try:
        container = PostgresContainer("postgres:18-alpine")
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"Postgres 18 container unavailable (is Docker running?): {exc}", broken=True)

    try:
        yield _container_config(container)
    finally:
        container.stop()


@pytest.fixture(scope="session")
def _cdc_container():
    from pathlib import Path

    try:
        import docker
        from testcontainers.postgres import PostgresContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers/docker not installed")

    tag = "ferryman-pg-wal2json:16"
    dockerfile_dir = Path(__file__).resolve().parents[1] / "wal2json"
    try:
        # Build a wal2json-capable Postgres image (no stock image ships the plugin).
        # Docker layer-caches it, so this is a one-time cost.
        docker.from_env().images.build(path=str(dockerfile_dir), tag=tag, rm=True)
        container = PostgresContainer(tag).with_command(
            "postgres -c wal_level=logical -c max_wal_senders=10 -c max_replication_slots=10"
            # From 16.15 a slot may only use the plugins listed here (default pgoutput,
            # test_decoding), so wal2json must be added, as on any real source server.
            " -c output_plugin_libraries=pgoutput,test_decoding,wal2json"
        )
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"CDC wal2json container unavailable (is Docker running?): {exc}", broken=True)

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


_MSSQL_PASSWORD = "Ferryman!Pass123"


@pytest.fixture(scope="session")
def _mssql_container():
    # Integration tests for the Azure SQL source run against a real SQL Server container
    # (T-SQL/wire-compatible with Azure SQL). They skip unless pyodbc + its ODBC driver
    # AND Docker are available — that heavy setup lives in the worker image / CI, not on
    # every dev machine.
    try:
        import pyodbc
    except Exception as exc:  # ImportError or missing native libodbc
        unavailable("MSSQL", f"pyodbc / ODBC driver unavailable: {exc}")
    # The tests mix autocommit helper connections with the source's own (autocommit off).
    # Through the ODBC pool a helper could get a connection still in implicit-transaction
    # mode, leave its DDL uncommitted, and block any other session touching the table.
    pyodbc.pooling = False
    try:
        from testcontainers.mssql import SqlServerContainer
    except ImportError:
        unavailable("MSSQL", "testcontainers mssql module not installed")
    try:
        container = SqlServerContainer(
            "mcr.microsoft.com/mssql/server:2022-CU27-GDR2-ubuntu-22.04", password=_MSSQL_PASSWORD
        )
        started(container)
    except Exception as exc:
        unavailable("MSSQL", f"SQL Server container unavailable (is Docker running?): {exc}", broken=True)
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


_MYSQL_PASSWORD = "ferryman-test"


def _mysql_server(image: str, *options: str):
    # A MySQL or MariaDB server with its binary log as CDC needs it (the MySQL source's
    # cdc_prerequisites). Both images take the same root password variable under their own names.
    try:
        import pymysql
        from testcontainers.core.container import DockerContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers or pymysql not installed")
    try:
        container = (
            DockerContainer(image)
            .with_env("MYSQL_ROOT_PASSWORD", _MYSQL_PASSWORD)
            .with_env("MARIADB_ROOT_PASSWORD", _MYSQL_PASSWORD)
            .with_exposed_ports(3306)
            .with_command(" ".join(["--server-id=1", "--binlog-format=ROW", "--binlog-row-metadata=FULL", *options]))
        )
        started(container)
        deadline = time.monotonic() + 120
        while True:
            try:
                pymysql.connect(
                    host=container.get_container_host_ip(),
                    port=int(container.get_exposed_port(3306)),
                    user="root",
                    password=_MYSQL_PASSWORD,
                ).close()
                break
            except pymysql.err.MySQLError:
                if time.monotonic() > deadline:
                    container.stop()
                    raise
                time.sleep(0.5)
    except Exception as exc:
        unavailable("DOCKER", f"{image} container unavailable (is Docker running?): {exc}", broken=True)
    return container


def _mysql_database(container) -> dict:
    # A database of its own for each test: nothing to reset, and no test sees another's tables.
    import pymysql

    config = {
        "host": container.get_container_host_ip(),
        "port": int(container.get_exposed_port(3306)),
        "user": "root",
        "password": _MYSQL_PASSWORD,
        "database": f"t_{uuid.uuid4().hex[:12]}",
    }
    conn = pymysql.connect(**{k: v for k, v in config.items() if k != "database"}, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE `{config['database']}`")
    finally:
        conn.close()
    return config


@pytest.fixture(scope="session")
def _mysql_container():
    container = _mysql_server("mysql:8.4")
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def mysql_config(_mysql_container):
    return _mysql_database(_mysql_container)


@pytest.fixture(scope="session")
def _mysql_folding_container():
    # A server that takes names differing only in case for one table, as MySQL on Windows does.
    container = _mysql_server("mysql:8.4", "--lower-case-table-names=1")
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def mysql_folding_config(_mysql_folding_container):
    return _mysql_database(_mysql_folding_container)


@pytest.fixture(scope="session")
def _mariadb_container():
    container = _mysql_server("mariadb:11.4", "--log-bin")
    try:
        yield container
    finally:
        container.stop()


@pytest.fixture
def mariadb_config(_mariadb_container):
    return _mysql_database(_mariadb_container)


@pytest.fixture(scope="session")
def azurite():
    # The Blob service's emulator, for the Delta reader and writer: delta-rs makes its own
    # connections, so the FakeStorage the other Blob tests patch in can't stand in for it.
    # 3.35.0 refused every Delta commit after version 1 ("Invalid table version: 1").
    try:
        from testcontainers.azurite import AzuriteContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")
    try:
        container = AzuriteContainer("mcr.microsoft.com/azure-storage/azurite:3.37.0")
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"Azurite container unavailable (is Docker running?): {exc}", broken=True)
    try:
        yield container
    finally:
        container.stop()


# The emulator's fixed account key, which Microsoft publishes: it opens nothing but an emulator.
COSMOS_EMULATOR_KEY = "C2y6yDjf5/R+ob0N8A7Cgv30VRDJIWEHLM+4QDU5DE2nQ9nDuVTqobD4b8mGGyPMbIZnqyMsEcaGQy67XIw/Jw=="
# The Linux emulator's tag moves, so the image is named by its digest too.
_COSMOS_EMULATOR = (
    "mcr.microsoft.com/cosmosdb/linux/azure-cosmos-emulator:vnext-preview"
    "@sha256:c274ac17c19a5f74dbadbc99f259bc49a8640a03f6789f54d7f76cbfc33ff6b6"
)


@pytest.fixture(scope="session")
def cosmos_emulator():
    # Cosmos DB's emulator, for the Cosmos DB source's own requests (test_azure_cosmos_emulator.py):
    # the change feed and a container's usage as Microsoft's code answers them, where
    # test_azure_cosmos.py's FakeClient answers as the connector expects. Yields its URL.
    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")
    try:
        container = DockerContainer(_COSMOS_EMULATOR).with_command("--protocol http").with_exposed_ports(8081)
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"Cosmos DB emulator unavailable (is Docker running?): {exc}", broken=True)
    try:
        from azure.cosmos import CosmosClient

        url = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8081)}/"
        deadline = time.monotonic() + 120
        while True:
            try:
                with CosmosClient(url, COSMOS_EMULATOR_KEY, enable_endpoint_discovery=False) as client:
                    list(client.list_databases())
                break
            except Exception as exc:
                if time.monotonic() > deadline:
                    unavailable("DOCKER", f"Cosmos DB emulator didn't answer: {exc}", broken=True)
                time.sleep(1)
        yield url
    finally:
        container.stop()


MINIO_KEY_ID, MINIO_KEY_SECRET, MINIO_REGION = (
    "AKIAIOSFODNN7EXAMPLE",
    "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "eu-west-1",
)


@pytest.fixture(scope="session")
def minio():
    # An S3 server that isn't ours, for the S3 connector's own requests (test_s3_minio.py): MinIO
    # works out each request's Signature Version 4 itself, where s3_fake.FakeS3 checks one with
    # the signer that made it. MinIO's own images left Docker Hub in 2025; this is the last
    # release as Bitnami built it, kept under bitnamilegacy.
    try:
        from testcontainers.core.container import DockerContainer
    except ImportError:
        unavailable("DOCKER", "testcontainers not installed")
    try:
        container = (
            DockerContainer("bitnamilegacy/minio:2025.4.22")
            .with_env("MINIO_ROOT_USER", MINIO_KEY_ID)
            .with_env("MINIO_ROOT_PASSWORD", MINIO_KEY_SECRET)
            .with_env("MINIO_REGION", MINIO_REGION)
            .with_exposed_ports(9000)
        )
        started(container)
    except Exception as exc:
        unavailable("DOCKER", f"MinIO container unavailable (is Docker running?): {exc}", broken=True)
    try:
        import botocore.session
        from botocore.config import Config

        host, port = container.get_container_host_ip(), int(container.get_exposed_port(9000))

        def client(service="s3", key_id=MINIO_KEY_ID, secret=MINIO_KEY_SECRET, attempts=1):
            return botocore.session.Session().create_client(
                service,
                region_name=MINIO_REGION,
                endpoint_url=f"http://{host}:{port}",
                aws_access_key_id=key_id,
                aws_secret_access_key=secret,
                config=Config(s3={"addressing_style": "path"}, retries={"total_max_attempts": attempts}),
            )

        deadline = time.monotonic() + 60
        while True:
            try:
                client().list_buckets()
                break
            except Exception as exc:
                if time.monotonic() > deadline:
                    unavailable("DOCKER", f"MinIO did not start within a minute: {exc}", broken=True)
                time.sleep(0.5)

        def logs(lines=40):
            # What MinIO itself said last, for a failure whose cause the request's error hides.
            said = b"".join(container.get_logs()).decode(errors="replace").splitlines()
            return "\n".join(said[-lines:])

        yield SimpleNamespace(host=host, port=port, client=client, logs=logs)
    finally:
        container.stop()


def _blob():
    from ferryman.connectors.object_store import StoredFile

    return StoredFile


class _Storage:
    # The listings, checks and deletes the destination makes through _BlobService, answered by
    # the emulator through its SDK.
    def __init__(self, container_client):
        self._cc = container_client

    def probe(self, container):
        pass

    def containers(self):
        return ["data"]

    def has_blobs(self, container, prefix):
        return next(iter(self._cc.list_blobs(name_starts_with=prefix)), None) is not None

    def blobs(self, container, prefix, limit=None):
        return [
            _blob()(name=b.name, modified=b.last_modified, size=b.size, etag=b.etag)
            for b in self._cc.list_blobs(name_starts_with=prefix)
        ], None

    def delete(self, container, name):
        self._cc.delete_blob(name)


@pytest.fixture
def lake(azurite, mocker):
    # A container of its own on Azurite, and the Delta destination's place in it pointed there:
    # the Delta destination's tests and the destination contract (test_destination_contract.py).
    from azure.storage.blob import (
        BlobServiceClient,
        ContainerSasPermissions,
        generate_container_sas,
    )

    from ferryman.connectors.destinations.azure_blob import AzureBlobDestination

    account, key = azurite.account_name, azurite.account_key
    endpoint = f"http://{azurite.get_container_host_ip()}:{azurite.get_exposed_port(10000)}/{account}"
    container = f"c{uuid.uuid4().hex[:12]}"
    client = BlobServiceClient.from_connection_string(azurite.get_connection_string(), api_version="2023-11-03")
    client.create_container(container)
    sas = generate_container_sas(
        account,
        container,
        account_key=key,
        expiry=datetime.now(timezone.utc) + timedelta(days=3650),
        permission=ContainerSasPermissions(read=True, add=True, create=True, write=True, list=True),
    )
    on_storage = {"account_name": account, "azure_storage_endpoint": endpoint, "allow_http": "true"}
    location = AzureBlobDestination._location

    def emulated(self, folder, named=None):
        found, options = location(self, folder, named)
        assert (found, options["sas_token"]) == (f"az://data/{folder}", sas)
        return f"az://{container}/{folder}", {**options, **on_storage}

    mocker.patch.object(AzureBlobDestination, "_location", emulated)
    return SimpleNamespace(
        sas=sas,
        storage=_Storage(client.get_container_client(container)),
        uri=lambda folder: f"az://{container}/{folder}",
        options={**on_storage, "account_key": key},
        container_client=client.get_container_client(container),
    )


def _snowflake_key(value: str) -> str:
    # The base64 of a whole PEM decodes to text with its BEGIN line; the PEM's body alone decodes
    # to the key's DER, which isn't text, and is passed as it is.
    import base64
    import binascii

    try:
        decoded = base64.b64decode(value).decode()
    except (binascii.Error, UnicodeDecodeError):
        return value
    return decoded if "-----BEGIN" in decoded else value


@pytest.fixture
def snowflake_config(mocker):
    # A real account, since Snowflake has no container: the private key (base64 of its PEM, or the
    # PEM's own base64 body, which the connector takes as it is) and
    # the account come from the environment, never the repository. Each test writes a schema of
    # its own, dropped after. The Snowflake workflow (run by hand) sets them, with FERRYMAN_REQUIRE_SNOWFLAKE.
    # The endpoint check is patched out, as the Cosmos DB tests do (a sandbox behind a proxy can't
    # resolve the account's host); test_snowflake_destination.py tests that connect() makes it.
    import os

    from ferryman.connectors.destinations import snowflake
    from ferryman.connectors.endpoints import Endpoint

    mocker.patch.object(snowflake, "check_endpoint", return_value=Endpoint("192.0.2.30", False))

    key, account = os.environ.get("SNOWFLAKE_TEST_PRIVATE_KEY_B64"), os.environ.get("SNOWFLAKE_TEST_ACCOUNT")
    if not key or not account:
        unavailable("SNOWFLAKE", "no Snowflake test account (SNOWFLAKE_TEST_ACCOUNT, SNOWFLAKE_TEST_PRIVATE_KEY_B64)")
    try:
        import snowflake.connector  # noqa: F401 -- only whether it is installed
    except ImportError:
        unavailable("SNOWFLAKE", "snowflake-connector-python not installed")
    from ferryman.connectors.destinations.snowflake import SnowflakeDestination

    config = {
        "account": account,
        "user": os.environ.get("SNOWFLAKE_TEST_USER", "FERRYMAN_DEV"),
        "role": os.environ.get("SNOWFLAKE_TEST_ROLE", "FERRYMAN_DEV_ROLE"),
        "warehouse": os.environ.get("SNOWFLAKE_TEST_WAREHOUSE", "FERRYMAN_DEV_WH"),
        "database": os.environ.get("SNOWFLAKE_TEST_DATABASE", "FERRYMAN_DEV"),
        "schema": f"C_{uuid.uuid4().hex[:12].upper()}",
        "private_key": _snowflake_key(key),
    }
    admin = SnowflakeDestination()
    try:
        admin.connect(config)
        admin.create_namespace(config["schema"])
    except Exception as exc:
        admin.close()
        unavailable("SNOWFLAKE", f"Snowflake test account unavailable: {exc}", broken=True)
    try:
        yield config
    finally:
        try:
            admin._run(f'DROP SCHEMA IF EXISTS "{config["schema"]}"')
        finally:
            admin.close()


@pytest.fixture
def s3(mocker):
    # Amazon S3 as the connector's REST client reaches it (s3_fake.FakeS3), in place of the
    # pinned pool: the S3 source's tests and the source contract (test_source_contract.py).
    from ferryman.connectors import object_store
    from ferryman.connectors.endpoints import Endpoint
    from ferryman.connectors.sources import s3 as s3_source
    from tests.connectors.s3_fake import FakeS3

    fake = FakeS3()
    mocker.patch.object(s3_source, "check_endpoint", return_value=Endpoint("192.0.2.20", False))
    fake.pinned = mocker.patch.object(object_store, "pinned_pool", return_value=fake)
    mocker.patch.object(object_store, "proxied", return_value=False)
    return fake
