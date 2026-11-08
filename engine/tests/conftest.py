import os
import sqlite3
import uuid

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

import argon2

import dataroute.api.security as security
from dataroute.db.base import Base
from dataroute.db.models.tenant import Tenant
from dataroute.db.models.connection import Connection
from dataroute.db.models.pipeline import Pipeline
from dataroute.db.models.pipeline_run import PipelineRun
from dataroute.db.models.pipeline_slot import PipelineSlot  # noqa: F401
from dataroute.db.models.run_claim import RunClaim
from dataroute.db.models.secret import Secret  # noqa: F401
from dataroute.db.models.audit import AuditEvent  # noqa: F401
from dataroute.db.models.alert import AlertChannel, AlertDelivery  # noqa: F401
from dataroute.db.models.api_key import ApiKey  # noqa: F401
from dataroute.db.models.cloud_credential import CloudCredential  # noqa: F401
from dataroute.db.models.role import Role  # noqa: F401
from dataroute.db.models.user import User  # noqa: F401

# Production's argon2 costs about 65 ms a hash and as much to verify, and most API tests make users
# and sign in: it was half the API suite's time (321 s to 181 s). Tests hash with the cheapest
# parameters; test_security checks production keeps strong ones.
security._ph = argon2.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
security.DUMMY_HASH = security._ph.hash("dataroute-no-such-user")


def unavailable(kind: str, reason: str, *, broken: bool = False):
    # Integration fixtures skip when Docker or the ODBC driver is missing, which is right on
    # a laptop and wrong in CI, where a broken setup would otherwise pass green with the
    # integration tests silently skipped. CI sets DATAROUTE_REQUIRE_<kind> where the
    # dependency must exist.
    #
    # `broken` is for something that is installed but did not answer (Docker's daemon is not
    # running): on a dev machine that is almost always a mistake, and skipping it printed a
    # green run with 30 integration tests not run. It fails unless
    # DATAROUTE_ALLOW_SKIP_<kind> says skipping is intended. Something that is simply not
    # installed still skips.
    if os.environ.get(f"DATAROUTE_REQUIRE_{kind}"):
        pytest.fail(f"{reason} (DATAROUTE_REQUIRE_{kind} is set)", pytrace=False)
    if broken and not os.environ.get(f"DATAROUTE_ALLOW_SKIP_{kind}"):
        pytest.fail(
            f"{reason}. Start it, or set DATAROUTE_ALLOW_SKIP_{kind}=1 to skip these tests "
            "on purpose.",
            pytrace=False,
        )
    pytest.skip(reason)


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
