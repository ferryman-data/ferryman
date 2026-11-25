import socket
import threading
import time
from unittest.mock import MagicMock

import psycopg2
import pytest
from psycopg2.extras import LogicalReplicationConnection

from ferryman.connectors.destinations.postgres import PostgresDestination
from ferryman.connectors.endpoints import Endpoint
from ferryman.connectors.pg_server import _identifier, check_server
from ferryman.connectors.sources.postgres import PostgresSource
from ferryman.errors import PipelineConfigError
from tests.conftest import unavailable
from tests.connectors.conftest import _container_config

_ELSEWHERE = Endpoint("10.0.0.5", control_plane=False)


def _relay(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


@pytest.fixture
def another_route(pg_config):
    # The same server at another address and port, as a pooler or a published port gives it:
    # a listener on 127.0.0.2 that relays to the container.
    listener = socket.create_server(("127.0.0.2", 0))

    def serve():
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            server = socket.create_connection((pg_config["host"], pg_config["port"]))
            threading.Thread(target=_relay, args=(client, server), daemon=True).start()
            threading.Thread(target=_relay, args=(server, client), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield {**pg_config, "host": "127.0.0.2", "port": listener.getsockname()[1]}
    finally:
        listener.close()


def _url(config) -> str:
    return "postgresql://{user}:{password}@{host}:{port}/{dbname}".format(**config)


@pytest.fixture
def control_plane(pg_config, monkeypatch):
    monkeypatch.setenv("FERRYMAN_DB_URL", _url(pg_config))
    return pg_config


def _admin(config, *statements):
    conn = psycopg2.connect(**config)
    conn.autocommit = True
    with conn.cursor() as cur:
        for statement in statements:
            cur.execute(statement)
    conn.close()


@pytest.fixture
def plain_role(pg_config):
    # A role with no grants of its own, in a database of its own on the same server.
    _admin(
        pg_config,
        "DROP DATABASE IF EXISTS elsewhere WITH (FORCE)",
        "DROP ROLE IF EXISTS plain",
        "CREATE ROLE plain LOGIN PASSWORD 'plain'",
        "CREATE DATABASE elsewhere",
    )
    try:
        yield {"dbname": "elsewhere", "user": "plain", "password": "plain"}
    finally:
        _admin(pg_config, "DROP DATABASE IF EXISTS elsewhere WITH (FORCE)", "DROP ROLE IF EXISTS plain")


def _start(image, *, command=None, entrypoint=None, env=None):
    try:
        import docker
    except ImportError:
        unavailable("DOCKER", "docker not installed")
    try:
        return docker.from_env().containers.run(
            image,
            command,
            entrypoint=entrypoint,
            environment=env or {},
            ports={"5432/tcp": ("127.0.0.1", None)},
            detach=True,
            remove=True,
        )
    except Exception as exc:
        unavailable("DOCKER", f"Postgres container unavailable (is Docker running?): {exc}", broken=True)


def _reachable(container, **login) -> dict:
    deadline = time.monotonic() + 60
    while True:
        container.reload()
        bound = container.ports.get("5432/tcp")
        config = {"host": "127.0.0.1", "port": int(bound[0]["HostPort"]), **login} if bound else None
        try:
            psycopg2.connect(**config).close() if config else None
            if config:
                return config
        except psycopg2.OperationalError:
            pass
        if time.monotonic() > deadline:
            raise RuntimeError(f"Postgres in {container.name} did not start: {container.logs().decode()[-2000:]}")
        time.sleep(0.3)


@pytest.fixture(scope="module")
def another_server():
    container = _start("postgres:16-alpine", env={"POSTGRES_PASSWORD": "test", "POSTGRES_USER": "test"})
    try:
        yield _reachable(container, dbname="test", user="test", password="test")
    finally:
        container.stop(timeout=1)


@pytest.fixture(scope="module")
def replica(_pg_container):
    # A physical replica of the tests' server: pg_basebackup from it, then recovery.
    primary = _pg_container.get_wrapped_container()
    primary.exec_run(
        ["sh", "-c", "echo 'host replication all all scram-sha-256' >> \"$PGDATA/pg_hba.conf\""], user="postgres"
    )
    login = {"dbname": _pg_container.dbname, "user": _pg_container.username, "password": _pg_container.password}
    _admin(_container_config(_pg_container), "SELECT pg_reload_conf()")
    primary.reload()
    address = next(iter(primary.attrs["NetworkSettings"]["Networks"].values()))["IPAddress"]
    container = _start(
        "postgres:16-alpine",
        entrypoint=["sh", "-c"],
        command=[
            f'su postgres -c \'pg_basebackup -h {address} -U {login["user"]} -D "$PGDATA" -R -X stream '
            f'&& chmod 700 "$PGDATA" && exec postgres\''
        ],
        env={"PGPASSWORD": login["password"]},
    )
    try:
        yield _reachable(container, **login)
    finally:
        container.stop(timeout=1)


def _source(config) -> PostgresSource:
    source = PostgresSource()
    source.connect(config)
    return source


def test_the_control_plane_reached_by_another_address_and_port_is_refused(control_plane, another_route):
    # 336: the address check passes it, since 127.0.0.2 on another port is not the URL's.
    source = PostgresSource()
    with pytest.raises(PipelineConfigError, match="control-plane database server"):
        source.connect(another_route)
    assert source._conn.closed


def test_another_database_of_the_control_planes_server_is_refused_to_a_plain_role(
    control_plane, another_route, plain_role
):
    # The server, not the database: what check_endpoint refuses by address. pg_locks shows a
    # role with no grants the locks of every database.
    with pytest.raises(PipelineConfigError, match="control-plane database server"):
        _source({**another_route, **plain_role})


def test_another_server_is_allowed(control_plane, another_server):
    source = _source(another_server)
    try:
        assert source.list_namespaces() == ["public"]
    finally:
        source.close()


def test_a_replica_of_the_control_plane_is_refused(control_plane, replica):
    # It holds the same users and secrets, and shares no locks with its primary: only the
    # system identifier it was copied with says what it is.
    with pytest.raises(PipelineConfigError, match="control-plane database server"):
        _source(replica)


def test_the_lock_decides_where_the_identifier_cannot_be_read(control_plane, another_route, plain_role, replica):
    # A managed service may keep pg_control_system() from a plain role. The same server is
    # still found by its lock; its replica no longer is, the known limit.
    _admin(
        {**control_plane, "dbname": "elsewhere"},
        "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM PUBLIC",
    )
    with pytest.raises(PipelineConfigError, match="control-plane database server"):
        _source({**another_route, **plain_role})
    for _ in range(50):
        try:
            _source({**replica, **plain_role}).close()
            break
        except psycopg2.OperationalError:
            # The database and its role reach the replica a moment after the primary has them.
            time.sleep(0.2)
    else:
        pytest.fail("the replica never took a connection to the new database")


def test_a_role_that_may_not_take_the_lock_is_refused_with_the_grant_it_needs(control_plane, another_route, plain_role):
    _admin(
        {**control_plane, "dbname": "elsewhere"},
        "REVOKE EXECUTE ON FUNCTION pg_catalog.pg_advisory_xact_lock(bigint) FROM PUBLIC",
    )
    with pytest.raises(PipelineConfigError, match="grant it EXECUTE on pg_catalog.pg_advisory_xact_lock"):
        _source({**another_route, **plain_role})


def test_a_destination_by_another_route_is_refused_unless_the_deployment_allows_it(
    control_plane, another_route, monkeypatch
):
    with pytest.raises(PipelineConfigError, match="FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION=true"):
        PostgresDestination().connect(another_route)
    monkeypatch.setenv("FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    destination = PostgresDestination()
    destination.connect({**another_route, "schema": "results"})
    try:
        assert destination._control_plane is True
    finally:
        destination.close()


def test_an_allowed_destination_by_another_route_still_keeps_out_of_ferrymans_schema(
    control_plane, another_route, monkeypatch
):
    # The accident 336 allowed: REPLACE of a stream named "users" into the schema holding
    # Ferryman's tables. Known for the control plane, the connection gets the schema check.
    _admin(control_plane, "CREATE TABLE public.alembic_version (version_num text)")
    monkeypatch.setenv("FERRYMAN_ALLOW_CONTROL_PLANE_DESTINATION", "true")
    with pytest.raises(PipelineConfigError, match="holds Ferryman's own tables"):
        PostgresDestination().connect(another_route)


def test_a_replication_connection_is_checked_as_any_other(control_plane, another_route, another_server):
    # CDC opens a second connection, which a balancer may hand to another server than the first.
    repl = psycopg2.connect(connection_factory=LogicalReplicationConnection, **another_route)
    with pytest.raises(PipelineConfigError, match="control-plane database server"):
        check_server(repl, _ELSEWHERE, replication=True)
    assert repl.closed
    repl = psycopg2.connect(connection_factory=LogicalReplicationConnection, **another_server)
    try:
        assert check_server(repl, _ELSEWHERE, replication=True) is _ELSEWHERE
        with repl.cursor() as cur:
            cur.execute("SELECT 1")
            assert cur.fetchone() == (1,)
    finally:
        repl.close()


def test_the_check_leaves_no_transaction_open(control_plane, another_server):
    conn = psycopg2.connect(**another_server)
    try:
        check_server(conn, _ELSEWHERE)
        assert conn.info.transaction_status == psycopg2.extensions.TRANSACTION_STATUS_IDLE
    finally:
        conn.close()


def test_a_control_plane_that_cannot_be_reached_fails_the_connect_and_is_retried(monkeypatch, another_server):
    # Never "not the control plane": an OperationalError is FAILED and retried, not CONFIG_ERROR.
    # The connection just opened is closed: no caller has it yet to close it.
    monkeypatch.setenv("FERRYMAN_DB_URL", "postgresql://u:p@127.0.0.1:1/ferryman")
    source = PostgresSource()
    with pytest.raises(Exception) as raised:
        source.connect(another_server)
    assert not isinstance(raised.value, PipelineConfigError)
    assert source._conn.closed


def _answering(error):
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.execute.side_effect = error
    return conn


@pytest.mark.parametrize(
    "refusal",
    [psycopg2.errors.InsufficientPrivilege, psycopg2.errors.UndefinedFunction, psycopg2.errors.FeatureNotSupported],
)
def test_only_a_server_that_wont_give_its_identifier_is_left_to_the_lock(refusal):
    conn = _answering(refusal())
    assert _identifier(conn, replication=False) is None
    conn.rollback.assert_called_once()


@pytest.mark.parametrize("failure", [psycopg2.errors.QueryCanceled, psycopg2.OperationalError])
def test_an_identifier_query_that_fails_any_other_way_fails_the_check(failure):
    # Review of #521 (Copilot): taken for "won't tell", a statement timeout on a replica of the
    # control plane, which no lock finds, let the connection through.
    with pytest.raises(failure):
        _identifier(_answering(failure()), replication=False)


def test_a_check_that_fails_closes_the_connection_it_was_checking(control_plane, another_server, mocker):
    conn = psycopg2.connect(**another_server)
    mocker.patch("ferryman.connectors.pg_server._identifier", side_effect=psycopg2.errors.QueryCanceled())
    with pytest.raises(psycopg2.errors.QueryCanceled):
        check_server(conn, _ELSEWHERE)
    assert conn.closed


def test_a_look_that_waits_on_the_lock_is_given_up_and_the_connect_retried(control_plane, another_route, mocker):
    # Review of #521 (Copilot): through one exhausted transaction pooler, Ferryman's look waits
    # for the server connection the lock's transaction holds. Stood in for here by a look that
    # waits on the lock itself: it ends only once the lock is let go.
    def waits(own, key):
        with own.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (key,))
        own.rollback()
        return True

    mocker.patch("ferryman.connectors.pg_server._sees", side_effect=waits)
    mocker.patch("ferryman.connectors.pg_server._LOOK_SECONDS", 0.5)
    conn = psycopg2.connect(**another_route)
    started = time.monotonic()
    with pytest.raises(ConnectionError, match="did not answer within 0.5 seconds"):
        check_server(conn, _ELSEWHERE)
    assert time.monotonic() - started < 5
    assert conn.closed


def test_a_look_that_never_ends_closes_ferrymans_connection_when_it_does(control_plane, another_server, mocker):
    release, owns = threading.Event(), []

    def stuck(own, key):
        owns.append(own.dbapi_connection)
        release.wait(30)
        return False

    mocker.patch("ferryman.connectors.pg_server._sees", side_effect=stuck)
    mocker.patch("ferryman.connectors.pg_server._LOOK_SECONDS", 0.2)
    conn = psycopg2.connect(**another_server)
    with pytest.raises(ConnectionError):
        check_server(conn, _ELSEWHERE)
    assert conn.closed
    release.set()
    deadline = time.monotonic() + 10
    while not owns[0].closed and time.monotonic() < deadline:
        time.sleep(0.05)
    assert owns[0].closed


def test_a_control_plane_connection_that_waits_to_open_is_given_up_before_any_lock(control_plane, mocker):
    # Review of #521 (Copilot): the executor's own transaction can hold the pooler's last
    # server connection while it connects, and opening Ferryman's connection then waits on it.
    release, opened = threading.Event(), MagicMock()

    def waits():
        release.wait(30)
        return opened

    mocker.patch("ferryman.connectors.pg_server._engine").return_value.raw_connection.side_effect = waits
    mocker.patch("ferryman.connectors.pg_server._LOOK_SECONDS", 0.2)
    conn = MagicMock()
    with pytest.raises(ConnectionError):
        check_server(conn, _ELSEWHERE)
    conn.cursor.assert_not_called()
    conn.close.assert_called_once()
    release.set()
    deadline = time.monotonic() + 10
    while not opened.close.called and time.monotonic() < deadline:
        time.sleep(0.05)
    opened.close.assert_called_once()


def test_a_look_that_fails_fails_the_check(control_plane, another_server, mocker):
    mocker.patch("ferryman.connectors.pg_server._sees", side_effect=psycopg2.OperationalError("gone"))
    conn = psycopg2.connect(**another_server)
    with pytest.raises(psycopg2.OperationalError):
        check_server(conn, _ELSEWHERE)
    assert conn.closed


def test_a_database_that_is_not_postgres_has_no_server_to_ask():
    conn = MagicMock()
    assert check_server(conn, _ELSEWHERE) is _ELSEWHERE
    conn.cursor.assert_not_called()


def test_an_endpoint_already_known_for_the_control_plane_is_not_asked_again(control_plane):
    conn = MagicMock()
    known = Endpoint("127.0.0.1", control_plane=True)
    assert check_server(conn, known, destination=True) is known
    conn.cursor.assert_not_called()
