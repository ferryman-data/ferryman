import os
import sqlite3
import time
import uuid

import argon2
import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

import ferryman.api.security as security
from ferryman.db.base import Base
from ferryman.db.models.connection import Connection
from ferryman.db.models.tenant import Tenant

# Production's argon2 costs about 65 ms a hash and as much to verify, and most API tests make users
# and sign in: it was half the API suite's time (321 s to 181 s). Tests hash with the cheapest
# parameters; test_security checks production keeps strong ones.
security._ph = argon2.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
security.DUMMY_HASH = security._ph.hash("ferryman-no-such-user")


def unavailable(kind: str, reason: str, *, broken: bool = False):
    # Integration fixtures skip when Docker or the ODBC driver is missing, which is right on
    # a laptop and wrong in CI, where a broken setup would otherwise pass green with the
    # integration tests silently skipped. CI sets FERRYMAN_REQUIRE_<kind> where the
    # dependency must exist.
    #
    # `broken` is for something that is installed but did not answer (Docker's daemon is not
    # running): on a dev machine that is almost always a mistake, and skipping it printed a
    # green run with 30 integration tests not run. It fails unless
    # FERRYMAN_ALLOW_SKIP_<kind> says skipping is intended. Something that is simply not
    # installed still skips.
    if os.environ.get(f"FERRYMAN_REQUIRE_{kind}"):
        pytest.fail(f"{reason} (FERRYMAN_REQUIRE_{kind} is set)", pytrace=False)
    if broken and not os.environ.get(f"FERRYMAN_ALLOW_SKIP_{kind}"):
        pytest.fail(
            f"{reason}. Start it, or set FERRYMAN_ALLOW_SKIP_{kind}=1 to skip these tests on purpose.",
            pytrace=False,
        )
    pytest.skip(reason)


def started(container, waits=(5, 20)):
    # Starts a test's container, pulling its image again when the pull failed: one failed pull
    # once failed every test of a fixture (testing-ci-branching.md). A registry's refusal is the
    # pull's own error; a pull that broke off part-way shows only as "No such image" afterwards,
    # since docker-py reads a pull's answer without looking at it. Nothing else is tried again:
    # a daemon that isn't running, or a container that didn't come up, fails at once as before.
    from docker.errors import APIError, ImageNotFound

    for wait in (*waits, None):
        try:
            return container.start()
        except APIError as exc:
            pulling = "/images/create" in str(getattr(exc.response, "url", ""))
            if wait is None or not (pulling or isinstance(exc, ImageNotFound)):
                raise
            time.sleep(wait)


@event.listens_for(Engine, "connect")
def _enforce_sqlite_foreign_keys(dbapi_connection, _record):
    # SQLite ignores foreign keys unless asked, per connection; Postgres always enforces
    # them, so without this an FK-violation bug (deleting a referenced row) passed here.
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")


@pytest.fixture(scope="function")
def db_engine():
    engine = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(scope="function")
def session(db_engine):
    with Session(db_engine) as sess:
        yield sess


@pytest.fixture
def tenant(session) -> Tenant:
    t = Tenant(id=uuid.uuid4(), name="default")
    session.add(t)
    session.commit()
    session.refresh(t)
    return t


@pytest.fixture
def source_config(session, tenant) -> Connection:
    sc = Connection(
        is_source=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Test Source",
        connector="postgres",
        config={"host": "localhost"},
    )
    session.add(sc)
    session.commit()
    session.refresh(sc)
    return sc


@pytest.fixture
def dest_config(session, tenant) -> Connection:
    dc = Connection(
        is_destination=True,
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="Test Dest",
        connector="postgres",
        config={"host": "localhost"},
    )
    session.add(dc)
    session.commit()
    session.refresh(dc)
    return dc


@pytest.fixture(autouse=True)
def _no_control_plane_server():
    # Unset, FERRYMAN_DB_URL names a PostgreSQL on localhost, and every PostgreSQL connector
    # asks that server whether it is the one just connected to (pg_server.check_server). A
    # SQLite control plane has no server to ask. A test of the guard names its own. A patch of
    # its own, not the test's `monkeypatch`: a test that calls `monkeypatch.undo()` would
    # undo this with it.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FERRYMAN_DB_URL", "sqlite://")
        yield
