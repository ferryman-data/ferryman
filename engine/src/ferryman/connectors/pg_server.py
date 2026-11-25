import functools
import secrets
import threading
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
# How long Ferryman's own connection may take to say whether it sees the lock.
_LOOK_SECONDS = 10.0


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
    look = _Look(_engine(db_url).raw_connection(), key)
    try:
        held = _hold(conn, key, replication)
        try:
            seen = held and look.seen(conn, replication)
        finally:
            _end(conn, replication)
        if seen:
            return True
        ours = _identifier(look.own, replication=False)
        return ours is not None and ours == _identifier(conn, replication)
    finally:
        look.close()


class _Look(threading.Thread):
    # The look runs on a thread, so that it can be given up on: where both connections go
    # through one transaction pooler with no server connection to spare, the lock's transaction
    # holds the one the look waits for, and neither ends before the pooler's own timeout, if it
    # has one. Past the deadline the lock is let go, which frees that connection, and the check
    # fails, retried. A look still waiting after that closes Ferryman's connection itself when
    # it ends: closing one mid-statement from another thread waits for the statement.
    def __init__(self, own: Any, key: int) -> None:
        super().__init__(daemon=True)
        self.own = own
        self._key = key
        self._lock = threading.Lock()
        self._answer: bool | BaseException | None = None
        self._left = False

    def run(self) -> None:
        try:
            answer: bool | BaseException = _sees(self.own, self._key)
        except BaseException as error:
            answer = error
        with self._lock:
            self._answer = answer
            if self._left:
                self.own.close()

    def seen(self, conn: Any, replication: bool) -> bool:
        self.start()
        self.join(_LOOK_SECONDS)
        if self.is_alive():
            _end(conn, replication)
            self.join(_LOOK_SECONDS)
            raise ConnectionError(
                f"Ferryman's own database did not say within {_LOOK_SECONDS:g} seconds whether this "
                "connection's server is its own; if both are reached through one connection pooler, "
                "its pool may have no connection to spare"
            )
        if isinstance(self._answer, BaseException):
            raise self._answer
        return bool(self._answer)

    def close(self) -> None:
        with self._lock:
            if self._answer is None and self.is_alive():
                self._left = True
                return
        self.own.close()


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
