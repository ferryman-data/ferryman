from datetime import datetime, timezone
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy import CursorResult, Engine, Result, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

# Bounds on a control-plane connection whose server has gone (a failover, a dropped network
# path): with none, a query on one blocked for over 400 seconds in a test and a scheduler
# tick sat on one for about four and a half minutes, ignoring SIGTERM throughout.
# tcp_user_timeout ends a request the server never acknowledges; the keepalives find a dead
# peer while a long query is quietly running. Neither limits how long a query may take.
POSTGRES_CONNECT_ARGS = {
    "connect_timeout": 10,
    "tcp_user_timeout": 30_000,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}


def build_engine(db_url: str) -> Engine:
    connect_args = POSTGRES_CONNECT_ARGS if make_url(db_url).get_backend_name() == "postgresql" else {}
    return create_engine(db_url, pool_pre_ping=True, connect_args=connect_args)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, class_=Session)


def database_now(session: Session) -> datetime:
    # The control plane's own clock, for a stamp that orders rows written by different
    # processes (a run's queued_at: the API and the scheduler both queue runs, and "the latest
    # run" is read by that order). The wall clock, not the transaction's start. SQLite, in the
    # tests, has one process and no clock finer than a second: there it is this process's.
    if session.get_bind().dialect.name == "postgresql":
        return cast(datetime, session.scalar(sa.select(sa.func.clock_timestamp())))
    return datetime.now(timezone.utc)


def rows_changed(result: Result[Any]) -> int:
    # How many rows an UPDATE, INSERT or DELETE touched. `Session.execute` is typed to return
    # a plain Result, which has no rowcount; for a DML statement it is always a CursorResult.
    return cast(CursorResult[Any], result).rowcount


def storable(text: str) -> str:
    # Text from outside (a driver's error, a server's answer) as Postgres takes it: it refuses a
    # NUL, and the driver a lone surrogate, each with a ValueError no caller waiting on the
    # database expects.
    return text.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")


def is_unique_violation(exc: IntegrityError) -> bool:
    # A unique index's refusal, as Postgres and SQLite each say it: the one IntegrityError a
    # caller that lost a race may take for an answer.
    return getattr(exc.orig, "pgcode", None) == "23505" or "UNIQUE constraint failed" in str(exc.orig)
