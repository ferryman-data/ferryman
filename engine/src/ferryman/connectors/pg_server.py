import functools
import queue
import secrets
import threading
from collections.abc import Callable
from typing import Any

import psycopg2
import psycopg2.errors
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from ferryman.config import Settings
from ferryman.connectors.endpoints import Endpoint, control_plane_refusal
from ferryman.db.session import POSTGRES_CONNECT_ARGS
from ferryman.errors import PipelineConfigError

_WONT_TELL = (
    psycopg2.errors.InsufficientPrivilege,
    psycopg2.errors.UndefinedFunction,
    psycopg2.errors.FeatureNotSupported,
)
# How long Ferryman's own connection may take over each step of the check.
_LOOK_SECONDS = 10.0


def connection_schema(schema_description: str) -> dict:
    # The settings of a PostgreSQL connection, which its source and its destination share: they
    # differ only in what the schema is for.
    return {
        "type": "object",
        "properties": {
            "host": {
                "type": "string",
                "title": "Host",
                "examples": ["db.internal"],
                "description": "Hostname or IP address.",
            },
            "port": {
                "type": "integer",
                "title": "Port",
                "minimum": 1,
                "maximum": 65535,
                "examples": [5432],
                "x-pair": True,
                "description": "Defaults to 5432.",
                "x-width": "short",
            },
            "dbname": {
                "type": "string",
                "title": "Database",
                "examples": ["app"],
            },
            "schema": {
                "type": "string",
                "title": "Schema",
                "examples": ["public"],
                "x-pair": True,
                "description": schema_description,
            },
            "sslmode": {
                "type": "string",
                "title": "SSL mode",
                "enum": ["disable", "allow", "prefer", "require", "verify-ca", "verify-full"],
                "description": "How strictly the connection is encrypted. Default leaves it to the server's preference.",
            },
            "user": {
                "type": "string",
                "title": "User",
                "x-group": "credentials",
            },
            "password": {
                "type": "string",
                "title": "Password",
                "x-secret": True,
                "description": "Stored encrypted; never returned.",
            },
        },
        "required": ["host", "dbname", "user"],
        # A misspelled key (ssl_mode) was silently ignored, dropping the TLS requirement.
        "additionalProperties": False,
    }


def check_server(conn: Any, endpoint: Endpoint, *, destination: bool = False, replication: bool = False) -> Endpoint:
    # check_endpoint compares addresses, and Ferryman's own server reached by another route (a
    # pooler, a published port, a second interface) has another address (#336). So every
    # PostgreSQL connection is asked, once open and before anything else is sent on it, whether
    # its server is the control plane's. The connection is closed when it is refused.
    settings = Settings()
    if make_url(settings.db_url).get_backend_name() != "postgresql" or endpoint.control_plane:
        return endpoint
    try:
        same = _same_server(conn, settings.db_url, replication)
    except BaseException:
        # No caller has the connection yet to close it: a connector that failed to connect is
        # never handed on, and the replication connection's own cleanup starts after this.
        conn.close()
        raise
    if not same:
        return endpoint
    if destination and settings.allow_control_plane_destination:
        return Endpoint(endpoint.address, control_plane=True)
    conn.close()
    raise control_plane_refusal("this connection's server", destination)


def _same_server(conn: Any, db_url: str, replication: bool) -> bool:
    # Two tests. An advisory lock this connection takes is looked for through Ferryman's own:
    # pg_locks shows every database's, to any role, so seeing it means one server, and the
    # answer is read on Ferryman's side, where the connection's role decides nothing. A copy of
    # the control plane (a physical replica, a restored backup) holds the same users and secrets
    # and shares no locks with it: it is known by the system identifier it was copied with,
    # where both servers let a plain role read it. Where either doesn't, the lock alone decides.
    key = secrets.randbits(64) - (1 << 63)
    own = _Own(db_url)
    try:
        own.ask(lambda _: None)
        held = _hold(conn, key, replication)
        try:
            seen = held and own.ask(lambda ours: _sees(ours, key))
        finally:
            _end(conn, replication)
        if seen:
            return True
        ours = own.ask(lambda ours: _identifier(ours, replication=False))
        return ours is not None and ours == _identifier(conn, replication)
    finally:
        own.close()


class _Own:
    # Ferryman's own connection, opened and used on a thread, so that each step can be given up
    # on at a deadline. Reached through a transaction pooler with no server connection to
    # spare, a step waits for one: on the one the lock's transaction holds, or, opening the
    # connection, on one a caller's transaction holds for as long as this connect takes (the
    # executor's session). Neither ends before the pooler's own timeout, if it has one. Given up
    # on, the step fails the check, retried, and the lock is let go as after any failure. The
    # thread closes the connection, once the step it is on ends: closing one mid-statement from
    # another thread waits for the statement.
    def __init__(self, db_url: str) -> None:
        self._db_url = db_url
        self._calls: queue.SimpleQueue[tuple[Callable[[Any], Any], list[Any], threading.Event] | None]
        self._calls = queue.SimpleQueue()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        conn: Any = None
        try:
            while (call := self._calls.get()) is not None:
                step, answer, done = call
                try:
                    if conn is None:
                        conn = _engine(self._db_url).raw_connection()
                    answer.append(step(conn))
                except BaseException as error:
                    answer.append(error)
                done.set()
        finally:
            if conn is not None:
                conn.close()

    def ask(self, step: Callable[[Any], Any]) -> Any:
        answer: list[Any] = []
        done = threading.Event()
        self._calls.put((step, answer, done))
        if not done.wait(_LOOK_SECONDS):
            raise ConnectionError(
                f"Ferryman's own database did not answer within {_LOOK_SECONDS:g} seconds while checking "
                "whether this connection's server is its own; if it is reached through a connection "
                "pooler, its pool may have no connection to spare"
            )
        if isinstance(answer[0], BaseException):
            raise answer[0]
        return answer[0]

    def close(self) -> None:
        self._calls.put(None)


@functools.lru_cache(maxsize=4)
def _engine(db_url: str) -> sa.Engine:
    # Unpooled: a connector connects from the API's request threads and the worker's run, and
    # neither should hold a control-plane connection between checks.
    return sa.create_engine(db_url, poolclass=NullPool, connect_args=POSTGRES_CONNECT_ARGS)


def _hold(conn: Any, key: int, replication: bool) -> bool:
    # Held by a transaction, never the session: behind a pooler in transaction mode a session
    # lock is taken on whichever server connection ran the statement and kept after it. A
    # replication connection has no transaction until it is told to begin one.
    with conn.cursor() as cur:
        if replication:
            cur.execute("BEGIN")
        try:
            cur.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (key,))
        except psycopg2.errors.UndefinedFunction:
            # A server without advisory locks is not PostgreSQL itself, so not Ferryman's.
            return False
        except psycopg2.errors.InsufficientPrivilege:
            raise PipelineConfigError(
                "this role may not call pg_advisory_xact_lock, which Ferryman uses to tell this server "
                "from its own; grant it EXECUTE on pg_catalog.pg_advisory_xact_lock(bigint)"
            ) from None
    return True


def _end(conn: Any, replication: bool) -> None:
    if replication:
        with conn.cursor() as cur:
            cur.execute("ROLLBACK")
    else:
        conn.rollback()


def _sees(own: Any, key: int) -> bool:
    with own.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' "
            "AND classid::bigint = %s AND objid::bigint = %s AND objsubid = 1)",
            ((key >> 32) & 0xFFFFFFFF, key & 0xFFFFFFFF),
        )
        (seen,) = cur.fetchone()
    own.rollback()
    return bool(seen)


def _identifier(conn: Any, replication: bool) -> int | None:
    # None only when the server says it won't tell (a managed service may keep
    # pg_control_system() from a plain role, or not have it): the lock has already answered for
    # it. Any other failure (a timeout, a cancel, a lost connection) raises and fails the check:
    # taken for "won't tell", it let a replica through for as long as the query kept failing.
    try:
        with conn.cursor() as cur:
            if replication:
                cur.execute("IDENTIFY_SYSTEM")
            else:
                cur.execute("SELECT system_identifier FROM pg_catalog.pg_control_system()")
            (identifier, *_) = cur.fetchone()
    except _WONT_TELL:
        if not replication:
            conn.rollback()
        return None
    if not replication:
        conn.rollback()
    return int(identifier)
